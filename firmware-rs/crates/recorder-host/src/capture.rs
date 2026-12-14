use recorder_core::adpcm::{self, AdpcmError, BLOCK_BYTES, BLOCK_SAMPLES};
use recorder_core::frame::{self, FrameError, FrameHeader};
use thiserror::Error;

#[derive(Debug, Error)]
pub enum CaptureError {
    #[error("malformed frame: {0}")]
    Frame(#[from] FrameError),
    #[error("sequence gap: expected chunk {expected}, received {received}")]
    SequenceGap { expected: u32, received: u32 },
    #[error("chunk payload is not a whole number of ADPCM blocks")]
    TruncatedBlock,
    #[error("boot id changed from {previous:08x} to {current:08x} mid-capture")]
    BootChanged { previous: u32, current: u32 },
    #[error("sample rate changed from {previous} to {current} mid-capture")]
    RateChanged { previous: u32, current: u32 },
    #[error("corrupt ADPCM block: {0}")]
    Adpcm(#[from] AdpcmError),
}

#[derive(Clone, Debug)]
pub struct Chunk {
    pub header: FrameHeader,
    pub bytes: Vec<u8>,
}

impl Chunk {
    pub fn samples(&self) -> usize {
        usize::from(self.header.blocks) * BLOCK_SAMPLES
    }
}

#[derive(Debug, Default)]
pub struct Capture {
    chunks: Vec<Chunk>,
}

impl Capture {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn from_text(text: &str) -> Result<Self, CaptureError> {
        let mut capture = Self::new();
        for line in text.lines() {
            capture.push_line(line)?;
        }
        Ok(capture)
    }

    pub fn push_line(&mut self, line: &str) -> Result<Option<&Chunk>, CaptureError> {
        if !line.starts_with(frame::MAGIC) {
            return Ok(None);
        }
        let (header, payload) = frame::parse_frame(line)?;
        if let Some(last) = self.chunks.last() {
            if last.header.boot_id != header.boot_id {
                return Err(CaptureError::BootChanged {
                    previous: last.header.boot_id,
                    current: header.boot_id,
                });
            }
            if last.header.sample_rate != header.sample_rate {
                return Err(CaptureError::RateChanged {
                    previous: last.header.sample_rate,
                    current: header.sample_rate,
                });
            }
            let expected = last.header.seq.wrapping_add(1);
            if header.seq != expected {
                return Err(CaptureError::SequenceGap {
                    expected,
                    received: header.seq,
                });
            }
        }
        let mut bytes = vec![0u8; usize::from(header.blocks) * BLOCK_BYTES];
        frame::decode_payload(&header, payload, &mut bytes)?;
        self.chunks.push(Chunk { header, bytes });
        Ok(self.chunks.last())
    }

    pub fn chunks(&self) -> &[Chunk] {
        &self.chunks
    }

    pub fn is_empty(&self) -> bool {
        self.chunks.is_empty()
    }

    pub fn sample_rate(&self) -> Option<u32> {
        self.chunks.first().map(|chunk| chunk.header.sample_rate)
    }

    pub fn ends_cleanly(&self) -> bool {
        self.chunks
            .last()
            .is_some_and(|chunk| chunk.header.is_final)
    }

    pub fn total_bytes(&self) -> usize {
        self.chunks.iter().map(|chunk| chunk.bytes.len()).sum()
    }

    pub fn decode(&self) -> Result<Vec<i16>, CaptureError> {
        let mut pcm = Vec::with_capacity(self.chunks.iter().map(Chunk::samples).sum());
        let mut decoded = [0i16; BLOCK_SAMPLES];
        for chunk in &self.chunks {
            for block in chunk.bytes.chunks_exact(BLOCK_BYTES) {
                let block: &[u8; BLOCK_BYTES] =
                    block.try_into().map_err(|_| CaptureError::TruncatedBlock)?;
                adpcm::decode_block(block, &mut decoded)?;
                pcm.extend_from_slice(&decoded);
            }
        }
        Ok(pcm)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use recorder_core::chunk::ChunkBuilder;
    use recorder_core::frame::write_frame;
    use recorder_core::source::{AudioSource, Synth};
    use recorder_core::SAMPLE_RATE;

    fn capture_text(boot_id: u32, chunks: usize) -> (String, Vec<i16>) {
        let mut synth = Synth::new(SAMPLE_RATE);
        let mut pcm = vec![0i16; BLOCK_SAMPLES * 2 * chunks];
        synth.read(&mut pcm);
        let mut builder = ChunkBuilder::<2>::new();
        let mut text = String::from("ESP-ROM boot noise\n");
        builder.push(&pcm, |chunk| {
            write_frame(&mut text, boot_id, SAMPLE_RATE, &chunk).expect("string writes");
        });
        (text, pcm)
    }

    #[test]
    fn decodes_a_clean_capture_and_ignores_log_lines() -> anyhow::Result<()> {
        let (text, pcm) = capture_text(7, 5);
        let capture = Capture::from_text(&text)?;
        assert_eq!(capture.chunks().len(), 5);
        let decoded = capture.decode()?;
        assert_eq!(decoded.len(), pcm.len());
        let snr = crate::metrics::snr_db(&pcm, &decoded).expect("defined");
        assert!(snr > 20.0, "snr {snr}");
        Ok(())
    }

    #[test]
    fn detects_a_dropped_chunk() {
        let (text, _) = capture_text(7, 4);
        let mut lines: Vec<&str> = text.lines().collect();
        lines.remove(2);
        let result = Capture::from_text(&lines.join("\n"));
        assert!(matches!(
            result,
            Err(CaptureError::SequenceGap {
                expected: 1,
                received: 2
            })
        ));
    }

    #[test]
    fn detects_a_boot_change() {
        let (first, _) = capture_text(1, 1);
        let (second, _) = capture_text(2, 1);
        let mixed = format!(
            "{first}{}",
            second.replace("REC1 00000002 0", "REC1 00000002 1")
        );
        assert!(matches!(
            Capture::from_text(&mixed),
            Err(CaptureError::BootChanged { .. })
        ));
    }
}
