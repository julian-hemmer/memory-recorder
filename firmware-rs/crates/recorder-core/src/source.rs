pub trait AudioSource {
    fn read(&mut self, out: &mut [i16]) -> usize;
}

fn parabolic_sine(phase: u16) -> i32 {
    let p = i32::from(phase);
    let (x, sign) = if p < 0x8000 { (p, 1) } else { (p - 0x8000, -1) };
    let value = (x * (0x8000 - x)) >> 13;
    sign * value.min(i32::from(i16::MAX))
}

#[derive(Clone, Copy, Debug)]
pub struct Synth {
    tone_step: u16,
    overtone_step: u16,
    envelope_step: u16,
    tone_phase: u16,
    overtone_phase: u16,
    envelope_phase: u16,
    noise: u32,
}

impl Synth {
    pub const fn new(sample_rate: u32) -> Self {
        Self {
            tone_step: (440 * 65_536 / sample_rate) as u16,
            overtone_step: (1_250 * 65_536 / sample_rate) as u16,
            envelope_step: (3 * 65_536 / sample_rate) as u16,
            tone_phase: 0,
            overtone_phase: 0,
            envelope_phase: 0,
            noise: 0x1234_5678,
        }
    }

    fn next_sample(&mut self) -> i16 {
        let tone =
            (parabolic_sine(self.tone_phase) * 3 + parabolic_sine(self.overtone_phase) * 2) / 5;
        let envelope = (0x8000 + parabolic_sine(self.envelope_phase)) >> 1;
        self.noise = self
            .noise
            .wrapping_mul(1_664_525)
            .wrapping_add(1_013_904_223);
        let hiss = ((self.noise >> 20) & 0x1FF) as i32 - 256;
        self.tone_phase = self.tone_phase.wrapping_add(self.tone_step);
        self.overtone_phase = self.overtone_phase.wrapping_add(self.overtone_step);
        self.envelope_phase = self.envelope_phase.wrapping_add(self.envelope_step);
        let mixed = ((tone * envelope) >> 15) / 2 + hiss;
        mixed.clamp(i32::from(i16::MIN), i32::from(i16::MAX)) as i16
    }
}

impl AudioSource for Synth {
    fn read(&mut self, out: &mut [i16]) -> usize {
        for slot in out.iter_mut() {
            *slot = self.next_sample();
        }
        out.len()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::SAMPLE_RATE;

    #[test]
    fn is_deterministic() {
        let mut a = Synth::new(SAMPLE_RATE);
        let mut b = Synth::new(SAMPLE_RATE);
        let mut left = [0i16; 2048];
        let mut right = [0i16; 2048];
        a.read(&mut left);
        b.read(&mut right);
        assert_eq!(left, right);
    }

    #[test]
    fn has_audible_energy_without_clipping() {
        let mut synth = Synth::new(SAMPLE_RATE);
        let mut buffer = vec![0i16; SAMPLE_RATE as usize];
        synth.read(&mut buffer);
        let peak = buffer
            .iter()
            .map(|s| i32::from(*s).abs())
            .max()
            .unwrap_or(0);
        assert!(peak > 2_000);
        assert!(peak < i32::from(i16::MAX));
    }
}
