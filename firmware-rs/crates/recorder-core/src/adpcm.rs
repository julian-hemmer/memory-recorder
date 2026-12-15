use core::fmt;

pub const BLOCK_BYTES: usize = 256;
pub const BLOCK_SAMPLES: usize = 505;
const HEADER_BYTES: usize = 4;
const MAX_INDEX: i32 = 88;

const STEP_TABLE: [i32; 89] = [
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45, 50, 55, 60, 66,
    73, 80, 88, 97, 107, 118, 130, 143, 157, 173, 190, 209, 230, 253, 279, 307, 337, 371, 408, 449,
    494, 544, 598, 658, 724, 796, 876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272,
    2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358, 5894, 6484, 7132, 7845, 8630, 9493,
    10442, 11487, 12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767,
];

const INDEX_TABLE: [i32; 16] = [-1, -1, -1, -1, 2, 4, 6, 8, -1, -1, -1, -1, 2, 4, 6, 8];

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum AdpcmError {
    StepIndexOutOfRange(u8),
}

impl fmt::Display for AdpcmError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::StepIndexOutOfRange(index) => write!(f, "step index {index} is above 88"),
        }
    }
}

impl core::error::Error for AdpcmError {}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Encoder {
    index: u8,
}

impl Encoder {
    pub const fn new() -> Self {
        Self { index: 0 }
    }

    pub const fn step_index(&self) -> u8 {
        self.index
    }

    pub fn encode_block(&mut self, pcm: &[i16; BLOCK_SAMPLES], out: &mut [u8; BLOCK_BYTES]) {
        let mut predictor = i32::from(pcm[0]);
        let mut index = i32::from(self.index);
        out[..2].copy_from_slice(&pcm[0].to_le_bytes());
        out[2] = self.index;
        out[3] = 0;
        for (pair, byte) in pcm[1..].chunks_exact(2).zip(out[HEADER_BYTES..].iter_mut()) {
            let low = quantize(pair[0], &mut predictor, &mut index);
            let high = quantize(pair[1], &mut predictor, &mut index);
            *byte = low | (high << 4);
        }
        self.index = index as u8;
    }
}

fn quantize(sample: i16, predictor: &mut i32, index: &mut i32) -> u8 {
    let mut step = STEP_TABLE[*index as usize];
    let mut delta = i32::from(sample) - *predictor;
    let mut code = if delta < 0 { 8 } else { 0 };
    delta = delta.abs();
    let mut diff = delta + (step >> 3);
    if delta >= step {
        code |= 4;
        delta -= step;
    }
    step >>= 1;
    if delta >= step {
        code |= 2;
        delta -= step;
    }
    step >>= 1;
    if delta >= step {
        code |= 1;
        delta -= step;
    }
    diff -= delta;
    let next = if code & 8 != 0 {
        *predictor - diff
    } else {
        *predictor + diff
    };
    *predictor = next.clamp(i32::from(i16::MIN), i32::from(i16::MAX));
    *index = (*index + INDEX_TABLE[code as usize]).clamp(0, MAX_INDEX);
    code
}

fn dequantize(code: u8, predictor: &mut i32, index: &mut i32) {
    let step = STEP_TABLE[*index as usize];
    let mut diff = step >> 3;
    if code & 4 != 0 {
        diff += step;
    }
    if code & 2 != 0 {
        diff += step >> 1;
    }
    if code & 1 != 0 {
        diff += step >> 2;
    }
    let next = if code & 8 != 0 {
        *predictor - diff
    } else {
        *predictor + diff
    };
    *predictor = next.clamp(i32::from(i16::MIN), i32::from(i16::MAX));
    *index = (*index + INDEX_TABLE[code as usize]).clamp(0, MAX_INDEX);
}

pub fn decode_block(
    block: &[u8; BLOCK_BYTES],
    out: &mut [i16; BLOCK_SAMPLES],
) -> Result<(), AdpcmError> {
    if i32::from(block[2]) > MAX_INDEX {
        return Err(AdpcmError::StepIndexOutOfRange(block[2]));
    }
    let mut predictor = i32::from(i16::from_le_bytes([block[0], block[1]]));
    let mut index = i32::from(block[2]);
    out[0] = predictor as i16;
    for (i, byte) in block[HEADER_BYTES..].iter().enumerate() {
        dequantize(byte & 0x0F, &mut predictor, &mut index);
        out[1 + 2 * i] = predictor as i16;
        dequantize(byte >> 4, &mut predictor, &mut index);
        out[2 + 2 * i] = predictor as i16;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use proptest::prelude::*;

    fn tone(len: usize, amplitude: f64) -> Vec<i16> {
        (0..len)
            .map(|n| {
                let t = n as f64 / 16_000.0;
                (amplitude * (2.0 * core::f64::consts::PI * 440.0 * t).sin()) as i16
            })
            .collect()
    }

    fn snr_db(reference: &[i16], decoded: &[i16]) -> f64 {
        let signal: f64 = reference.iter().map(|&s| f64::from(s).powi(2)).sum();
        let noise: f64 = reference
            .iter()
            .zip(decoded)
            .map(|(&a, &b)| (f64::from(a) - f64::from(b)).powi(2))
            .sum();
        10.0 * (signal / noise).log10()
    }

    fn roundtrip(pcm: &[i16]) -> Vec<i16> {
        let mut encoder = Encoder::new();
        let mut decoded = Vec::new();
        for block_pcm in pcm.chunks_exact(BLOCK_SAMPLES) {
            let mut input = [0i16; BLOCK_SAMPLES];
            input.copy_from_slice(block_pcm);
            let mut block = [0u8; BLOCK_BYTES];
            encoder.encode_block(&input, &mut block);
            let mut output = [0i16; BLOCK_SAMPLES];
            decode_block(&block, &mut output).expect("valid block");
            decoded.extend_from_slice(&output);
        }
        decoded
    }

    #[test]
    fn header_carries_first_sample_and_step_index() {
        let mut pcm = [0i16; BLOCK_SAMPLES];
        pcm[0] = -1234;
        let mut encoder = Encoder::new();
        let mut block = [0u8; BLOCK_BYTES];
        encoder.encode_block(&pcm, &mut block);
        assert_eq!(i16::from_le_bytes([block[0], block[1]]), -1234);
        assert_eq!(block[2], 0);
        assert_eq!(block[3], 0);
    }

    #[test]
    fn step_index_is_carried_between_blocks() {
        let pcm = tone(BLOCK_SAMPLES * 2, 20_000.0);
        let mut encoder = Encoder::new();
        let mut first = [0u8; BLOCK_BYTES];
        let mut second = [0u8; BLOCK_BYTES];
        let mut input = [0i16; BLOCK_SAMPLES];
        input.copy_from_slice(&pcm[..BLOCK_SAMPLES]);
        encoder.encode_block(&input, &mut first);
        let carried = encoder.step_index();
        input.copy_from_slice(&pcm[BLOCK_SAMPLES..]);
        encoder.encode_block(&input, &mut second);
        assert_eq!(second[2], carried);
    }

    #[test]
    fn tone_roundtrips_with_high_snr() {
        let pcm = tone(BLOCK_SAMPLES * 40, 12_000.0);
        let decoded = roundtrip(&pcm);
        assert!(snr_db(&pcm, &decoded) > 30.0);
    }

    #[test]
    fn silence_stays_silent() {
        let pcm = vec![0i16; BLOCK_SAMPLES * 4];
        let decoded = roundtrip(&pcm);
        assert!(decoded.iter().all(|&s| s.abs() <= 8));
    }

    #[test]
    fn corrupted_step_index_is_rejected() {
        let mut block = [0u8; BLOCK_BYTES];
        block[2] = 89;
        let mut out = [0i16; BLOCK_SAMPLES];
        assert_eq!(
            decode_block(&block, &mut out),
            Err(AdpcmError::StepIndexOutOfRange(89))
        );
    }

    proptest! {
        #[test]
        fn any_input_encodes_to_decodable_blocks(
            samples in proptest::collection::vec(any::<i16>(), BLOCK_SAMPLES * 3)
        ) {
            let mut encoder = Encoder::new();
            for block_pcm in samples.chunks_exact(BLOCK_SAMPLES) {
                let mut input = [0i16; BLOCK_SAMPLES];
                input.copy_from_slice(block_pcm);
                let mut block = [0u8; BLOCK_BYTES];
                encoder.encode_block(&input, &mut block);
                prop_assert!(block[2] <= 88);
                let mut output = [0i16; BLOCK_SAMPLES];
                prop_assert!(decode_block(&block, &mut output).is_ok());
                prop_assert_eq!(output[0], input[0]);
            }
        }
    }
}
