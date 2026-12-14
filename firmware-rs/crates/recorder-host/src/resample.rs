#[derive(Clone, Copy, Debug)]
pub struct Resampler {
    ratio: f64,
    accumulator: f64,
    filled: f64,
}

impl Resampler {
    pub fn new(input_rate: u32, output_rate: u32) -> Self {
        Self {
            ratio: f64::from(input_rate) / f64::from(output_rate),
            accumulator: 0.0,
            filled: 0.0,
        }
    }

    pub fn process(&mut self, input: &[f32], output: &mut Vec<f32>) {
        for &sample in input {
            let sample = f64::from(sample);
            let mut weight = 1.0;
            while weight > 0.0 {
                let needed = self.ratio - self.filled;
                if weight >= needed {
                    self.accumulator += sample * needed;
                    output.push((self.accumulator / self.ratio) as f32);
                    self.accumulator = 0.0;
                    self.filled = 0.0;
                    weight -= needed;
                } else {
                    self.accumulator += sample * weight;
                    self.filled += weight;
                    weight = 0.0;
                }
            }
        }
    }
}

pub fn to_pcm16(samples: &[f32]) -> Vec<i16> {
    samples
        .iter()
        .map(|&s| (s.clamp(-1.0, 1.0) * 32_767.0).round() as i16)
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn run(input_rate: u32, output_rate: u32, input: &[f32]) -> Vec<f32> {
        let mut resampler = Resampler::new(input_rate, output_rate);
        let mut out = Vec::new();
        resampler.process(input, &mut out);
        out
    }

    #[test]
    fn same_rate_is_identity() {
        let input: Vec<f32> = (0..100).map(|n| n as f32 / 100.0).collect();
        let out = run(16_000, 16_000, &input);
        assert_eq!(out.len(), input.len());
        for (a, b) in input.iter().zip(&out) {
            assert!((a - b).abs() < 1e-6);
        }
    }

    #[test]
    fn three_to_one_averages_triplets() {
        let out = run(48_000, 16_000, &[0.0, 0.3, 0.6, 1.0, 1.0, 1.0]);
        assert_eq!(out.len(), 2);
        assert!((out[0] - 0.3).abs() < 1e-6);
        assert!((out[1] - 1.0).abs() < 1e-6);
    }

    #[test]
    fn fractional_ratio_keeps_duration() {
        let input = vec![0.5f32; 44_100];
        let out = run(44_100, 16_000, &input);
        assert!((out.len() as i64 - 16_000).abs() <= 1);
        assert!(out.iter().all(|s| (s - 0.5).abs() < 1e-5));
    }

    #[test]
    fn streaming_in_pieces_matches_one_shot() {
        let input: Vec<f32> = (0..4410).map(|n| ((n * 13) % 200) as f32 / 200.0).collect();
        let whole = run(44_100, 16_000, &input);
        let mut resampler = Resampler::new(44_100, 16_000);
        let mut pieces = Vec::new();
        for piece in input.chunks(97) {
            resampler.process(piece, &mut pieces);
        }
        assert_eq!(whole.len(), pieces.len());
        for (a, b) in whole.iter().zip(&pieces) {
            assert!((a - b).abs() < 1e-5);
        }
    }

    #[test]
    fn pcm_conversion_clamps() {
        assert_eq!(to_pcm16(&[2.0, -2.0, 0.0]), vec![32_767, -32_767, 0]);
    }
}
