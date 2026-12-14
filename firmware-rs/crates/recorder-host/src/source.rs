use std::path::Path;

use anyhow::Result;
use recorder_core::source::{AudioSource, Synth};
use recorder_core::SAMPLE_RATE;

use crate::resample::{to_pcm16, Resampler};
use crate::wav;

pub const LINE_SAMPLES: usize = 320;

pub trait PcmSource {
    fn describe(&self) -> String;
    fn is_live(&self) -> bool;
    fn next_block(&mut self) -> Result<Option<Vec<i16>>>;
}

#[derive(Debug)]
pub struct SynthSource {
    synth: Synth,
    remaining: usize,
}

impl SynthSource {
    pub fn new(seconds: f64) -> Self {
        Self {
            synth: Synth::new(SAMPLE_RATE),
            remaining: (seconds * f64::from(SAMPLE_RATE)) as usize,
        }
    }
}

impl PcmSource for SynthSource {
    fn describe(&self) -> String {
        "synthetic tones".to_owned()
    }

    fn is_live(&self) -> bool {
        false
    }

    fn next_block(&mut self) -> Result<Option<Vec<i16>>> {
        if self.remaining == 0 {
            return Ok(None);
        }
        let take = self.remaining.min(LINE_SAMPLES);
        let mut block = vec![0i16; take];
        self.synth.read(&mut block);
        self.remaining -= take;
        Ok(Some(block))
    }
}

#[derive(Debug)]
pub struct WavSource {
    name: String,
    samples: Vec<i16>,
    position: usize,
    limit: usize,
}

impl WavSource {
    pub fn open(path: &Path, seconds: Option<f64>) -> Result<Self> {
        let (rate, mono) = wav::read_mono_f32(path)?;
        let mut resampler = Resampler::new(rate, SAMPLE_RATE);
        let mut converted = Vec::with_capacity(mono.len());
        resampler.process(&mono, &mut converted);
        let samples = to_pcm16(&converted);
        let limit = seconds
            .map_or(samples.len(), |s| (s * f64::from(SAMPLE_RATE)) as usize)
            .min(samples.len());
        Ok(Self {
            name: path.display().to_string(),
            samples,
            position: 0,
            limit,
        })
    }
}

impl PcmSource for WavSource {
    fn describe(&self) -> String {
        format!("file {}", self.name)
    }

    fn is_live(&self) -> bool {
        false
    }

    fn next_block(&mut self) -> Result<Option<Vec<i16>>> {
        if self.position >= self.limit {
            return Ok(None);
        }
        let end = (self.position + LINE_SAMPLES).min(self.limit);
        let block = self.samples[self.position..end].to_vec();
        self.position = end;
        Ok(Some(block))
    }
}
