use std::path::{Path, PathBuf};
use std::process::{Command as Process, ExitCode};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;

use anyhow::{bail, Context, Result};
use clap::{Args, Parser, Subcommand, ValueEnum};
use recorder_core::source::{AudioSource, Synth};
use recorder_core::SAMPLE_RATE;
use recorder_host::capture::Capture;
use recorder_host::emulate::{self, Options};
use recorder_host::metrics::snr_db;
use recorder_host::source::{PcmSource, SynthSource, WavSource};
use recorder_host::{qemu, wav};

#[derive(Parser)]
#[command(
    name = "recorder",
    version,
    about = "Emulate and test the memory recorder pin"
)]
struct Cli {
    #[command(subcommand)]
    command: Command,
}

#[derive(Subcommand)]
enum Command {
    Emulate(EmulateArgs),
    Verify(VerifyArgs),
    Devices,
    Doctor(DoctorArgs),
}

#[derive(Clone, Copy, ValueEnum)]
enum SourceKind {
    Mic,
    Wav,
    Synth,
}

#[derive(Args)]
struct EmulateArgs {
    #[arg(long, value_enum, default_value_t = SourceKind::Mic)]
    source: SourceKind,
    #[arg(long, help = "WAV file to stream when --source wav")]
    file: Option<PathBuf>,
    #[arg(long, help = "Stop after this many seconds")]
    seconds: Option<f64>,
    #[arg(long, help = "Microphone name, substring match")]
    device: Option<String>,
    #[arg(long, default_value = "recordings/emulator.wav")]
    out: PathBuf,
    #[arg(long, help = "Pace file and synthetic sources at real time")]
    realtime: bool,
    #[arg(long, help = "Fail when the decoded audio is below this SNR in dB")]
    min_snr: Option<f64>,
    #[arg(long)]
    image: Option<PathBuf>,
    #[arg(long)]
    qemu: Option<PathBuf>,
    #[arg(long, default_value_t = 60)]
    boot_timeout: u64,
    #[arg(short, long)]
    verbose: bool,
}

#[derive(Args)]
struct VerifyArgs {
    capture: PathBuf,
    #[arg(long, help = "Compare against the built-in synthetic source")]
    expect_synth: bool,
    #[arg(long)]
    min_snr: Option<f64>,
    #[arg(long)]
    wav: Option<PathBuf>,
}

#[derive(Args)]
struct DoctorArgs {
    #[arg(long)]
    image: Option<PathBuf>,
    #[arg(long)]
    qemu: Option<PathBuf>,
}

fn main() -> ExitCode {
    match run(Cli::parse()) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("error: {error:#}");
            ExitCode::FAILURE
        }
    }
}

fn run(cli: Cli) -> Result<()> {
    match cli.command {
        Command::Emulate(args) => emulate_command(&args),
        Command::Verify(args) => verify_command(&args),
        Command::Devices => devices_command(),
        Command::Doctor(args) => doctor_command(&args),
    }
}

fn open_source(args: &EmulateArgs) -> Result<Box<dyn PcmSource>> {
    match args.source {
        SourceKind::Synth => Ok(Box::new(SynthSource::new(args.seconds.unwrap_or(5.0)))),
        SourceKind::Wav => {
            let file = args.file.as_deref().context("--source wav needs --file")?;
            Ok(Box::new(WavSource::open(file, args.seconds)?))
        }
        SourceKind::Mic => open_microphone(args),
    }
}

#[cfg(feature = "mic")]
fn open_microphone(args: &EmulateArgs) -> Result<Box<dyn PcmSource>> {
    Ok(Box::new(recorder_host::mic::MicSource::open(
        args.device.as_deref(),
    )?))
}

#[cfg(not(feature = "mic"))]
fn open_microphone(_: &EmulateArgs) -> Result<Box<dyn PcmSource>> {
    bail!("this build has no microphone support, rebuild with the `mic` feature")
}

fn emulate_command(args: &EmulateArgs) -> Result<()> {
    let options = Options {
        qemu: qemu::locate_binary(args.qemu.as_deref())?,
        image: qemu::locate_image(args.image.as_deref())?,
        out: Some(args.out.clone()),
        realtime: args.realtime,
        verbose: args.verbose,
        boot_timeout: Duration::from_secs(args.boot_timeout),
    };
    let mut source = open_source(args)?;
    let stop = Arc::new(AtomicBool::new(false));
    {
        let stop = Arc::clone(&stop);
        ctrlc::set_handler(move || stop.store(true, Ordering::Relaxed))
            .context("installing the Ctrl-C handler")?;
    }
    if let (SourceKind::Mic, Some(seconds)) = (args.source, args.seconds) {
        let stop = Arc::clone(&stop);
        std::thread::spawn(move || {
            std::thread::sleep(Duration::from_secs_f64(seconds));
            stop.store(true, Ordering::Relaxed);
        });
    }
    if matches!(args.source, SourceKind::Mic) {
        eprintln!("recording from the microphone, press Ctrl-C to stop");
    }

    let report = emulate::run(source.as_mut(), &options, &stop)?;

    println!("chunks        {}", report.chunks);
    println!("audio         {:.2} s", report.audio_seconds());
    println!(
        "ADPCM         {} B ({:.1}:1 vs PCM)",
        report.adpcm_bytes,
        report.compression_ratio()
    );
    match report.snr_db {
        Some(snr) => println!("SNR           {snr:.1} dB"),
        None => println!("SNR           n/a (silent input)"),
    }
    println!(
        "clean end     {}",
        if report.clean_end { "yes" } else { "no" }
    );
    println!("wall time     {:.1} s", report.elapsed.as_secs_f64());
    println!("saved         {}", args.out.display());

    if !report.clean_end {
        bail!("the firmware never flushed its final chunk");
    }
    check_snr(report.snr_db, args.min_snr)
}

fn check_snr(measured: Option<f64>, minimum: Option<f64>) -> Result<()> {
    match (measured, minimum) {
        (Some(snr), Some(min)) if snr < min => {
            bail!("SNR {snr:.1} dB is below the {min:.1} dB floor")
        }
        (None, Some(_)) => bail!("SNR is undefined for silent input"),
        _ => Ok(()),
    }
}

fn verify_command(args: &VerifyArgs) -> Result<()> {
    let text = std::fs::read_to_string(&args.capture)
        .with_context(|| format!("reading {}", args.capture.display()))?;
    let capture = Capture::from_text(&text)?;
    if capture.is_empty() {
        bail!("no frames found in {}", args.capture.display());
    }
    let decoded = capture.decode()?;
    println!("chunks        {}", capture.chunks().len());
    println!(
        "audio         {:.2} s",
        decoded.len() as f64 / f64::from(capture.sample_rate().unwrap_or(SAMPLE_RATE))
    );
    println!(
        "clean end     {}",
        if capture.ends_cleanly() { "yes" } else { "no" }
    );
    if let Some(path) = &args.wav {
        wav::write_mono(path, capture.sample_rate().unwrap_or(SAMPLE_RATE), &decoded)?;
        println!("saved         {}", path.display());
    }
    if args.expect_synth {
        let mut reference = vec![0i16; decoded.len()];
        Synth::new(SAMPLE_RATE).read(&mut reference);
        let snr = snr_db(&reference, &decoded);
        match snr {
            Some(value) => println!("SNR vs synth  {value:.1} dB"),
            None => println!("SNR vs synth  n/a"),
        }
        return check_snr(snr, args.min_snr);
    }
    Ok(())
}

fn devices_command() -> Result<()> {
    #[cfg(feature = "mic")]
    {
        let names = recorder_host::mic::input_device_names()?;
        if names.is_empty() {
            bail!("no input devices found");
        }
        let default = recorder_host::mic::default_device_name();
        for name in names {
            let marker = if default.as_deref() == Some(name.as_str()) {
                "*"
            } else {
                " "
            };
            println!("{marker} {name}");
        }
        Ok(())
    }
    #[cfg(not(feature = "mic"))]
    bail!("this build has no microphone support")
}

fn doctor_command(args: &DoctorArgs) -> Result<()> {
    let mut problems = 0;
    let mut report = |label: &str, result: Result<String>| match result {
        Ok(detail) => println!("ok       {label:<14} {detail}"),
        Err(error) => {
            problems += 1;
            println!("MISSING  {label:<14} {error}");
        }
    };
    report(
        "qemu",
        qemu::locate_binary(args.qemu.as_deref()).and_then(|path| describe_qemu(&path)),
    );
    report(
        "firmware image",
        qemu::locate_image(args.image.as_deref()).and_then(|path| {
            if path.is_file() {
                Ok(path.display().to_string())
            } else {
                bail!("{} does not exist", path.display())
            }
        }),
    );
    #[cfg(feature = "mic")]
    report(
        "microphone",
        recorder_host::mic::default_device_name().context("no default input device"),
    );
    if problems > 0 {
        bail!("{problems} check(s) failed");
    }
    Ok(())
}

fn describe_qemu(path: &Path) -> Result<String> {
    let output = Process::new(path)
        .arg("--version")
        .output()
        .with_context(|| format!("running {}", path.display()))?;
    let first = String::from_utf8_lossy(&output.stdout)
        .lines()
        .next()
        .unwrap_or_default()
        .to_owned();
    Ok(format!("{first} ({})", path.display()))
}
