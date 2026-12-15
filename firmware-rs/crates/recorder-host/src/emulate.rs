use std::io::Write;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::RecvTimeoutError;
use std::time::{Duration, Instant};

use anyhow::{anyhow, bail, Context, Result};
use recorder_core::{link, SAMPLE_RATE};

use crate::capture::Capture;
use crate::metrics::snr_db;
use crate::qemu::Qemu;
use crate::source::PcmSource;
use crate::wav;

const FINISH_TIMEOUT: Duration = Duration::from_secs(20);

#[derive(Debug)]
pub struct Options {
    pub qemu: PathBuf,
    pub image: PathBuf,
    pub out: Option<PathBuf>,
    pub realtime: bool,
    pub verbose: bool,
    pub boot_timeout: Duration,
}

#[derive(Debug)]
pub struct Report {
    pub chunks: usize,
    pub adpcm_bytes: usize,
    pub samples_sent: usize,
    pub samples_decoded: usize,
    pub snr_db: Option<f64>,
    pub clean_end: bool,
    pub elapsed: Duration,
}

impl Report {
    pub fn audio_seconds(&self) -> f64 {
        self.samples_decoded as f64 / f64::from(SAMPLE_RATE)
    }

    pub fn compression_ratio(&self) -> f64 {
        if self.adpcm_bytes == 0 {
            return 0.0;
        }
        (self.samples_decoded * 2) as f64 / self.adpcm_bytes as f64
    }
}

pub fn run(source: &mut dyn PcmSource, options: &Options, stop: &AtomicBool) -> Result<Report> {
    let mut qemu = Qemu::spawn(&options.qemu, &options.image)?;
    let mut capture = Capture::new();
    wait_until_ready(&mut qemu, options, stop)?;
    eprintln!("emulator ready, streaming from {}", source.describe());

    let started = Instant::now();
    let mut sent: Vec<i16> = Vec::new();
    let mut message = String::new();
    while !stop.load(Ordering::Relaxed) {
        let Some(block) = source.next_block()? else {
            break;
        };
        if block.is_empty() {
            drain(&qemu, &mut capture, options, started)?;
            continue;
        }
        encode_message(&block, &mut message)?;
        qemu.send(&message)?;
        sent.extend_from_slice(&block);
        drain(&qemu, &mut capture, options, started)?;
        if options.realtime && !source.is_live() {
            let due = Duration::from_secs_f64(sent.len() as f64 / f64::from(SAMPLE_RATE));
            if let Some(wait) = due.checked_sub(started.elapsed()) {
                std::thread::sleep(wait);
            }
        }
        if qemu.has_exited()? {
            bail!("the emulator exited while audio was being streamed");
        }
    }

    qemu.send(&format!("{}\n", link::END_COMMAND))?;
    let deadline = Instant::now() + FINISH_TIMEOUT;
    while !capture.ends_cleanly() && Instant::now() < deadline {
        match qemu.lines().recv_timeout(Duration::from_millis(100)) {
            Ok(line) => handle_line(&mut capture, &line, options, started)?,
            Err(RecvTimeoutError::Timeout) => {}
            Err(RecvTimeoutError::Disconnected) => break,
        }
    }
    eprintln!();
    qemu.kill();

    if capture.is_empty() {
        bail!("the firmware produced no audio chunks");
    }
    let decoded = capture.decode()?;
    if let Some(path) = &options.out {
        wav::write_mono(path, capture.sample_rate().unwrap_or(SAMPLE_RATE), &decoded)?;
    }
    Ok(Report {
        chunks: capture.chunks().len(),
        adpcm_bytes: capture.total_bytes(),
        samples_sent: sent.len(),
        samples_decoded: decoded.len(),
        snr_db: snr_db(&sent, &decoded),
        clean_end: capture.ends_cleanly(),
        elapsed: started.elapsed(),
    })
}

fn encode_message(block: &[i16], message: &mut String) -> Result<()> {
    message.clear();
    link::write_mic_message(message, block)
        .map_err(|_| anyhow!("audio block does not fit one link message"))
}

fn wait_until_ready(qemu: &mut Qemu, options: &Options, stop: &AtomicBool) -> Result<()> {
    let deadline = Instant::now() + options.boot_timeout;
    let mut tail: Vec<String> = Vec::new();
    while Instant::now() < deadline && !stop.load(Ordering::Relaxed) {
        match qemu.lines().recv_timeout(Duration::from_millis(100)) {
            Ok(line) => {
                if options.verbose {
                    eprintln!("  fw: {line}");
                }
                if line.starts_with("READY") {
                    return Ok(());
                }
                tail.push(line);
                if tail.len() > 12 {
                    tail.remove(0);
                }
            }
            Err(RecvTimeoutError::Timeout) => {
                if qemu.has_exited()? {
                    break;
                }
            }
            Err(RecvTimeoutError::Disconnected) => break,
        }
    }
    bail!(
        "the firmware never reported READY, last output:\n{}",
        tail.join("\n")
    )
}

fn drain(qemu: &Qemu, capture: &mut Capture, options: &Options, started: Instant) -> Result<()> {
    while let Ok(line) = qemu.lines().try_recv() {
        handle_line(capture, &line, options, started)?;
    }
    Ok(())
}

fn handle_line(
    capture: &mut Capture,
    line: &str,
    options: &Options,
    started: Instant,
) -> Result<()> {
    let received = capture
        .push_line(line)
        .with_context(|| format!("invalid frame from the firmware: {line:.80}"))?
        .map(|chunk| (chunk.header.seq, chunk.bytes.len()));
    match received {
        Some((seq, _)) => {
            let seconds = capture.chunks().iter().map(|c| c.samples()).sum::<usize>() as f64
                / f64::from(SAMPLE_RATE);
            eprint!(
                "\r  {:6.1}s elapsed   chunk {:4}   {:6.1}s audio   {:7} B ADPCM ",
                started.elapsed().as_secs_f64(),
                seq,
                seconds,
                capture.total_bytes()
            );
            let _ = std::io::stderr().flush();
        }
        None if options.verbose => eprintln!("\n  fw: {line}"),
        None => {}
    }
    Ok(())
}
