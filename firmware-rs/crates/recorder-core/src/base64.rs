use core::fmt::{self, Write};

const ALPHABET: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum DecodeError {
    InvalidLength,
    InvalidByte(u8),
    OutputTooSmall,
}

impl fmt::Display for DecodeError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::InvalidLength => f.write_str("base64 length is not a multiple of 4"),
            Self::InvalidByte(byte) => write!(f, "invalid base64 byte 0x{byte:02x}"),
            Self::OutputTooSmall => f.write_str("output buffer too small for base64 payload"),
        }
    }
}

impl core::error::Error for DecodeError {}

pub const fn encoded_len(input_len: usize) -> usize {
    input_len.div_ceil(3) * 4
}

pub fn encode<W: Write>(input: &[u8], out: &mut W) -> fmt::Result {
    for group in input.chunks(3) {
        let b0 = group[0];
        let b1 = group.get(1).copied().unwrap_or(0);
        let b2 = group.get(2).copied().unwrap_or(0);
        out.write_char(ALPHABET[usize::from(b0 >> 2)] as char)?;
        out.write_char(ALPHABET[usize::from(((b0 & 0x03) << 4) | (b1 >> 4))] as char)?;
        if group.len() > 1 {
            out.write_char(ALPHABET[usize::from(((b1 & 0x0F) << 2) | (b2 >> 6))] as char)?;
        } else {
            out.write_char('=')?;
        }
        if group.len() > 2 {
            out.write_char(ALPHABET[usize::from(b2 & 0x3F)] as char)?;
        } else {
            out.write_char('=')?;
        }
    }
    Ok(())
}

fn value(byte: u8) -> Result<u8, DecodeError> {
    match byte {
        b'A'..=b'Z' => Ok(byte - b'A'),
        b'a'..=b'z' => Ok(byte - b'a' + 26),
        b'0'..=b'9' => Ok(byte - b'0' + 52),
        b'+' => Ok(62),
        b'/' => Ok(63),
        _ => Err(DecodeError::InvalidByte(byte)),
    }
}

pub fn decode(input: &str, out: &mut [u8]) -> Result<usize, DecodeError> {
    let bytes = input.as_bytes();
    if bytes.len() % 4 != 0 {
        return Err(DecodeError::InvalidLength);
    }
    let mut written = 0;
    for (index, group) in bytes.chunks_exact(4).enumerate() {
        let last = (index + 1) * 4 == bytes.len();
        let padding = if last {
            group.iter().rev().take_while(|&&b| b == b'=').count()
        } else {
            0
        };
        if padding > 2 {
            return Err(DecodeError::InvalidByte(b'='));
        }
        let mut acc = 0u32;
        for &byte in &group[..4 - padding] {
            acc = (acc << 6) | u32::from(value(byte)?);
        }
        acc <<= 6 * padding as u32;
        let produced = 3 - padding;
        let slot = out
            .get_mut(written..written + produced)
            .ok_or(DecodeError::OutputTooSmall)?;
        let triple = acc.to_be_bytes();
        slot.copy_from_slice(&triple[1..=produced]);
        written += produced;
    }
    Ok(written)
}

#[cfg(test)]
mod tests {
    use super::*;
    use proptest::prelude::*;

    fn encode_to_string(input: &[u8]) -> String {
        let mut out = String::new();
        encode(input, &mut out).expect("string writes cannot fail");
        out
    }

    #[test]
    fn matches_rfc4648_vectors() {
        assert_eq!(encode_to_string(b""), "");
        assert_eq!(encode_to_string(b"f"), "Zg==");
        assert_eq!(encode_to_string(b"fo"), "Zm8=");
        assert_eq!(encode_to_string(b"foo"), "Zm9v");
        assert_eq!(encode_to_string(b"foob"), "Zm9vYg==");
        assert_eq!(encode_to_string(b"fooba"), "Zm9vYmE=");
        assert_eq!(encode_to_string(b"foobar"), "Zm9vYmFy");
    }

    #[test]
    fn rejects_bad_input() {
        let mut out = [0u8; 8];
        assert_eq!(decode("abc", &mut out), Err(DecodeError::InvalidLength));
        assert_eq!(
            decode("ab!d", &mut out),
            Err(DecodeError::InvalidByte(b'!'))
        );
        let mut tiny = [0u8; 1];
        assert_eq!(decode("Zm9v", &mut tiny), Err(DecodeError::OutputTooSmall));
    }

    proptest! {
        #[test]
        fn roundtrips(input in proptest::collection::vec(any::<u8>(), 0..512)) {
            let text = encode_to_string(&input);
            prop_assert_eq!(text.len(), encoded_len(input.len()));
            let mut out = vec![0u8; input.len() + 3];
            let written = decode(&text, &mut out).expect("valid base64");
            prop_assert_eq!(&out[..written], &input[..]);
        }
    }
}
