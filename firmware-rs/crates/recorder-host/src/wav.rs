use std::path::Path;

use anyhow::{bail, Context, Result};

pub fn write_mono(path: &Path, sample_rate: u32, samples: &[i16]) -> Result<()> {
    if let Some(parent) = path.parent().filter(|p| !p.as_os_str().is_empty()) {
        std::fs::create_dir_all(parent)
            .with_context(|| format!("creating {}", parent.display()))?;
    }
    let spec = hound::WavSpec {
        channels: 1,
        sample_rate,
        bits_per_sample: 16,
        sample_format: hound::SampleFormat::Int,
    };
    let mut writer = hound::WavWriter::create(path, spec)
        .with_context(|| format!("creating {}", path.display()))?;
    for &sample in samples {
        writer.write_sample(sample)?;
    }
    writer.finalize()?;
    Ok(())
}

pub fn read_mono_f32(path: &Path) -> Result<(u32, Vec<f32>)> {
    let mut reader =
        hound::WavReader::open(path).with_context(|| format!("opening {}", path.display()))?;
    let spec = reader.spec();
    let channels = usize::from(spec.channels);
    if channels == 0 {
        bail!("{} declares zero channels", path.display());
    }
    let interleaved: Vec<f32> = match (spec.sample_format, spec.bits_per_sample) {
        (hound::SampleFormat::Float, 32) => reader.samples::<f32>().collect::<Result<_, _>>()?,
        (hound::SampleFormat::Int, bits @ 8..=32) => {
            let scale = 2f32.powi(i32::from(bits) - 1);
            reader
                .samples::<i32>()
                .map(|s| s.map(|v| v as f32 / scale))
                .collect::<Result<_, _>>()?
        }
        (format, bits) => bail!("unsupported WAV format {format:?} with {bits} bits"),
    };
    let mono = interleaved
        .chunks_exact(channels)
        .map(|frame| frame.iter().sum::<f32>() / channels as f32)
        .collect();
    Ok((spec.sample_rate, mono))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn written_file_reads_back() -> Result<()> {
        let dir = std::env::temp_dir().join(format!("recorder-wav-{}", std::process::id()));
        let path = dir.join("roundtrip.wav");
        let samples: Vec<i16> = (0..1000)
            .map(|n| (n * 31 % 20_000) as i16 - 10_000)
            .collect();
        write_mono(&path, 16_000, &samples)?;
        let (rate, read) = read_mono_f32(&path)?;
        assert_eq!(rate, 16_000);
        assert_eq!(read.len(), samples.len());
        for (a, b) in samples.iter().zip(&read) {
            assert!((f32::from(*a) / 32_768.0 - b).abs() < 1e-4);
        }
        std::fs::remove_dir_all(dir)?;
        Ok(())
    }
}
