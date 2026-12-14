use std::sync::atomic::AtomicBool;
use std::time::Duration;

use anyhow::{Context, Result};
use recorder_host::emulate::{self, Options};
use recorder_host::qemu;
use recorder_host::source::SynthSource;

fn options() -> Option<Options> {
    let qemu = qemu::locate_binary(None).ok()?;
    let image = qemu::locate_image(None).ok()?;
    Some(Options {
        qemu,
        image,
        out: None,
        realtime: false,
        verbose: false,
        boot_timeout: Duration::from_secs(60),
    })
}

#[test]
fn firmware_streams_decodable_audio_in_qemu() -> Result<()> {
    let Some(options) = options() else {
        eprintln!("QEMU or the firmware image is missing, skipping the emulator test");
        return Ok(());
    };
    let mut source = SynthSource::new(3.0);
    let report = emulate::run(&mut source, &options, &AtomicBool::new(false))?;
    assert!(report.clean_end);
    assert!(report.chunks >= 10);
    assert!(report.samples_decoded >= report.samples_sent);
    let snr = report.snr_db.context("synthetic audio is silent")?;
    assert!(snr > 25.0, "decoded audio is too noisy: {snr:.1} dB");
    assert!(report.compression_ratio() > 3.5);
    Ok(())
}

#[test]
fn firmware_survives_two_back_to_back_sessions() -> Result<()> {
    let Some(options) = options() else {
        return Ok(());
    };
    for _ in 0..2 {
        let mut source = SynthSource::new(1.0);
        let report = emulate::run(&mut source, &options, &AtomicBool::new(false))?;
        assert!(report.clean_end);
        assert!(report.chunks >= 3);
    }
    Ok(())
}
