use std::sync::mpsc::{self, Receiver, RecvTimeoutError};
use std::time::Duration;

use anyhow::{anyhow, bail, Context, Result};
use cpal::traits::{DeviceTrait, HostTrait, StreamTrait};
use cpal::{FromSample, Sample, SampleFormat, SizedSample};
use recorder_core::SAMPLE_RATE;

use crate::resample::{to_pcm16, Resampler};
use crate::source::{PcmSource, LINE_SAMPLES};

pub fn input_device_names() -> Result<Vec<String>> {
    let host = cpal::default_host();
    let devices = host.input_devices().context("listing input devices")?;
    Ok(devices
        .map(|device| {
            device
                .description()
                .map_or_else(|_| "unknown device".to_owned(), |d| d.name().to_owned())
        })
        .collect())
}

pub fn default_device_name() -> Option<String> {
    cpal::default_host()
        .default_input_device()
        .and_then(|device| device.description().ok())
        .map(|description| description.name().to_owned())
}

pub struct MicSource {
    name: String,
    receiver: Receiver<Vec<i16>>,
    pending: Vec<i16>,
    _stream: cpal::Stream,
}

impl std::fmt::Debug for MicSource {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("MicSource")
            .field("name", &self.name)
            .finish_non_exhaustive()
    }
}

impl MicSource {
    pub fn open(requested: Option<&str>) -> Result<Self> {
        let host = cpal::default_host();
        let device = match requested {
            Some(wanted) => host
                .input_devices()
                .context("listing input devices")?
                .find(|device| {
                    device
                        .description()
                        .is_ok_and(|d| d.name().to_lowercase().contains(&wanted.to_lowercase()))
                })
                .ok_or_else(|| anyhow!("no input device matching \"{wanted}\""))?,
            None => host
                .default_input_device()
                .ok_or_else(|| anyhow!("no default microphone found"))?,
        };
        let name = device
            .description()
            .map_or_else(|_| "unknown device".to_owned(), |d| d.name().to_owned());
        let supported = device
            .default_input_config()
            .with_context(|| format!("querying the format of {name}"))?;
        let format = supported.sample_format();
        let config: cpal::StreamConfig = supported.into();
        let (sender, receiver) = mpsc::channel();
        let stream = match format {
            SampleFormat::F32 => build::<f32>(&device, &config, sender)?,
            SampleFormat::I16 => build::<i16>(&device, &config, sender)?,
            SampleFormat::U16 => build::<u16>(&device, &config, sender)?,
            SampleFormat::I32 => build::<i32>(&device, &config, sender)?,
            other => bail!("unsupported microphone sample format {other:?}"),
        };
        stream.play().context("starting the microphone stream")?;
        Ok(Self {
            name,
            receiver,
            pending: Vec::with_capacity(LINE_SAMPLES * 2),
            _stream: stream,
        })
    }
}

fn build<T>(
    device: &cpal::Device,
    config: &cpal::StreamConfig,
    sender: mpsc::Sender<Vec<i16>>,
) -> Result<cpal::Stream>
where
    T: SizedSample,
    f32: FromSample<T>,
{
    let channels = usize::from(config.channels);
    let mut resampler = Resampler::new(config.sample_rate, SAMPLE_RATE);
    let mut mono = Vec::new();
    let mut resampled = Vec::new();
    device
        .build_input_stream(
            *config,
            move |data: &[T], _| {
                mono.clear();
                mono.extend(data.chunks_exact(channels).map(|frame| {
                    frame.iter().map(|&s| f32::from_sample(s)).sum::<f32>() / channels as f32
                }));
                resampled.clear();
                resampler.process(&mono, &mut resampled);
                let _ = sender.send(to_pcm16(&resampled));
            },
            |error| eprintln!("microphone stream error: {error}"),
            None,
        )
        .context("building the microphone stream")
}

impl PcmSource for MicSource {
    fn describe(&self) -> String {
        format!("microphone \"{}\"", self.name)
    }

    fn is_live(&self) -> bool {
        true
    }

    fn next_block(&mut self) -> Result<Option<Vec<i16>>> {
        while self.pending.len() < LINE_SAMPLES {
            match self.receiver.recv_timeout(Duration::from_millis(100)) {
                Ok(samples) => self.pending.extend(samples),
                Err(RecvTimeoutError::Timeout) => return Ok(Some(Vec::new())),
                Err(RecvTimeoutError::Disconnected) => bail!("microphone stream stopped"),
            }
        }
        let rest = self.pending.split_off(LINE_SAMPLES);
        Ok(Some(std::mem::replace(&mut self.pending, rest)))
    }
}
