use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use anyhow::{bail, Context, Result};
use recorder_core::adpcm::{Encoder, BLOCK_BYTES, BLOCK_SAMPLES};
use recorder_core::source::{AudioSource, Synth};
use recorder_core::SAMPLE_RATE;

fn repository_root() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../../..")
}

fn compile_c_encoder(tag: &str) -> Result<Option<PathBuf>> {
    let root = repository_root();
    let adpcm = root.join("firmware/components/adpcm");
    let helper = root.join("firmware/test_host/encode_stdin.c");
    if !adpcm.join("ima_adpcm.c").is_file() || !helper.is_file() {
        return Ok(None);
    }
    let binary = Path::new(env!("CARGO_TARGET_TMPDIR")).join(format!("encode_stdin_c_{tag}"));
    let Ok(status) = Command::new("gcc")
        .args(["-O2", "-std=c11", "-D_DEFAULT_SOURCE"])
        .arg(format!("-I{}", adpcm.join("include").display()))
        .arg(adpcm.join("ima_adpcm.c"))
        .arg(&helper)
        .arg("-o")
        .arg(&binary)
        .status()
    else {
        return Ok(None);
    };
    if !status.success() {
        bail!("the C encoder failed to compile");
    }
    Ok(Some(binary))
}

fn c_encode(binary: &Path, pcm: &[i16]) -> Result<Vec<u8>> {
    let mut child = Command::new(binary)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .context("starting the C encoder")?;
    let mut stdin = child.stdin.take().context("encoder stdin")?;
    let input: Vec<u8> = pcm.iter().flat_map(|s| s.to_le_bytes()).collect();
    let writer = std::thread::spawn(move || stdin.write_all(&input));
    let output = child.wait_with_output()?;
    writer
        .join()
        .map_err(|_| anyhow::anyhow!("writer thread panicked"))??;
    Ok(output.stdout)
}

fn rust_encode(pcm: &[i16]) -> Vec<u8> {
    let mut encoder = Encoder::new();
    let mut out = Vec::new();
    for block_pcm in pcm.chunks_exact(BLOCK_SAMPLES) {
        let mut input = [0i16; BLOCK_SAMPLES];
        input.copy_from_slice(block_pcm);
        let mut block = [0u8; BLOCK_BYTES];
        encoder.encode_block(&input, &mut block);
        out.extend_from_slice(&block);
    }
    out
}

fn assert_parity(name: &str, pcm: &[i16]) -> Result<()> {
    let Some(binary) = compile_c_encoder(name)? else {
        eprintln!("gcc or the C encoder sources are missing, skipping the parity check");
        return Ok(());
    };
    let expected = c_encode(&binary, pcm)?;
    let actual = rust_encode(pcm);
    assert_eq!(actual.len(), expected.len(), "{name}: length differs");
    for (index, (ours, theirs)) in actual
        .chunks_exact(BLOCK_BYTES)
        .zip(expected.chunks_exact(BLOCK_BYTES))
        .enumerate()
    {
        assert_eq!(
            ours, theirs,
            "{name}: block {index} differs from the C encoder"
        );
    }
    Ok(())
}

#[test]
fn matches_c_encoder_on_synthetic_speech_like_signal() -> Result<()> {
    let mut pcm = vec![0i16; BLOCK_SAMPLES * 200];
    Synth::new(SAMPLE_RATE).read(&mut pcm);
    assert_parity("synth", &pcm)
}

#[test]
fn matches_c_encoder_on_full_scale_noise() -> Result<()> {
    let mut state = 0x2545_F491u32;
    let pcm: Vec<i16> = (0..BLOCK_SAMPLES * 200)
        .map(|_| {
            state = state.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
            (state >> 16) as i16
        })
        .collect();
    assert_parity("noise", &pcm)
}

#[test]
fn matches_c_encoder_on_square_wave_at_the_rails() -> Result<()> {
    let pcm: Vec<i16> = (0..BLOCK_SAMPLES * 50)
        .map(|n| if (n / 5) % 2 == 0 { i16::MAX } else { i16::MIN })
        .collect();
    assert_parity("square", &pcm)
}
