use std::io::{Read, Write};
use std::process::{Command, Stdio};

use anyhow::{bail, Context, Result};
use recorder_core::adpcm::{decode_block, Encoder, BLOCK_BYTES, BLOCK_SAMPLES};
use recorder_core::source::{AudioSource, Synth};
use recorder_core::SAMPLE_RATE;
use recorder_host::metrics::snr_db;

fn ffmpeg_available() -> bool {
    Command::new("ffmpeg")
        .arg("-version")
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .is_ok_and(|status| status.success())
}

fn ima_wav(blocks: &[u8]) -> Vec<u8> {
    let data_len = blocks.len() as u32;
    let block_count = data_len / BLOCK_BYTES as u32;
    let byte_rate = SAMPLE_RATE * BLOCK_BYTES as u32 / BLOCK_SAMPLES as u32;
    let mut wav = Vec::new();
    wav.extend_from_slice(b"RIFF");
    wav.extend_from_slice(&(4 + 8 + 20 + 8 + 4 + 8 + data_len).to_le_bytes());
    wav.extend_from_slice(b"WAVEfmt ");
    wav.extend_from_slice(&20u32.to_le_bytes());
    wav.extend_from_slice(&0x0011u16.to_le_bytes());
    wav.extend_from_slice(&1u16.to_le_bytes());
    wav.extend_from_slice(&SAMPLE_RATE.to_le_bytes());
    wav.extend_from_slice(&byte_rate.to_le_bytes());
    wav.extend_from_slice(&(BLOCK_BYTES as u16).to_le_bytes());
    wav.extend_from_slice(&4u16.to_le_bytes());
    wav.extend_from_slice(&2u16.to_le_bytes());
    wav.extend_from_slice(&(BLOCK_SAMPLES as u16).to_le_bytes());
    wav.extend_from_slice(b"fact");
    wav.extend_from_slice(&4u32.to_le_bytes());
    wav.extend_from_slice(&(block_count * BLOCK_SAMPLES as u32).to_le_bytes());
    wav.extend_from_slice(b"data");
    wav.extend_from_slice(&data_len.to_le_bytes());
    wav.extend_from_slice(blocks);
    wav
}

fn ffmpeg_decode(wav: Vec<u8>) -> Result<Vec<i16>> {
    let mut child = Command::new("ffmpeg")
        .args(["-v", "error", "-f", "wav", "-i", "-", "-f", "s16le", "-"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::inherit())
        .spawn()
        .context("starting ffmpeg")?;
    let mut stdin = child.stdin.take().context("ffmpeg stdin")?;
    let writer = std::thread::spawn(move || stdin.write_all(&wav));
    let mut raw = Vec::new();
    child
        .stdout
        .take()
        .context("ffmpeg stdout")?
        .read_to_end(&mut raw)?;
    writer
        .join()
        .map_err(|_| anyhow::anyhow!("ffmpeg writer thread panicked"))??;
    if !child.wait()?.success() {
        bail!("ffmpeg failed to decode the stream");
    }
    Ok(raw
        .chunks_exact(2)
        .map(|pair| i16::from_le_bytes([pair[0], pair[1]]))
        .collect())
}

fn encode_all(pcm: &[i16]) -> Vec<u8> {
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

fn own_decode_all(stream: &[u8]) -> Result<Vec<i16>> {
    let mut out = Vec::new();
    for block in stream.chunks_exact(BLOCK_BYTES) {
        let block: &[u8; BLOCK_BYTES] = block.try_into()?;
        let mut decoded = [0i16; BLOCK_SAMPLES];
        decode_block(block, &mut decoded)?;
        out.extend_from_slice(&decoded);
    }
    Ok(out)
}

#[test]
fn reference_decoder_reads_our_stream() -> Result<()> {
    if !ffmpeg_available() {
        eprintln!("ffmpeg not installed, skipping the independent decoder check");
        return Ok(());
    }
    let mut pcm = vec![0i16; BLOCK_SAMPLES * 80];
    Synth::new(SAMPLE_RATE).read(&mut pcm);
    let stream = encode_all(&pcm);
    let ours = own_decode_all(&stream)?;
    let reference = ffmpeg_decode(ima_wav(&stream))?;
    assert_eq!(reference.len(), ours.len());
    let drift = snr_db(&ours, &reference).context("silent reference")?;
    assert!(
        drift > 45.0,
        "ffmpeg and our decoder disagree: {drift:.1} dB"
    );
    let fidelity = snr_db(&pcm, &reference).context("silent input")?;
    assert!(
        fidelity > 20.0,
        "ffmpeg decodes our stream poorly: {fidelity:.1} dB"
    );
    Ok(())
}
