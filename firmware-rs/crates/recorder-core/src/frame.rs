use core::fmt::{self, Write};

use crate::adpcm::BLOCK_BYTES;
use crate::base64;
use crate::chunk::ChunkRef;
use crate::crc::crc32;

pub const MAGIC: &str = "REC1";

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct FrameHeader {
    pub boot_id: u32,
    pub seq: u32,
    pub sample_rate: u32,
    pub blocks: u16,
    pub is_final: bool,
    pub crc32: u32,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum FrameError {
    NotAFrame,
    MissingField(&'static str),
    BadField(&'static str),
    TrailingData,
    PayloadLength { expected: usize, actual: usize },
    Crc { expected: u32, actual: u32 },
    Base64(base64::DecodeError),
}

impl fmt::Display for FrameError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::NotAFrame => f.write_str("line does not start with the frame magic"),
            Self::MissingField(name) => write!(f, "frame is missing the {name} field"),
            Self::BadField(name) => write!(f, "frame has a malformed {name} field"),
            Self::TrailingData => f.write_str("frame has unexpected trailing data"),
            Self::PayloadLength { expected, actual } => {
                write!(f, "payload is {actual} bytes, expected {expected}")
            }
            Self::Crc { expected, actual } => {
                write!(
                    f,
                    "crc mismatch: header {expected:08x}, payload {actual:08x}"
                )
            }
            Self::Base64(error) => write!(f, "{error}"),
        }
    }
}

impl core::error::Error for FrameError {}

impl From<base64::DecodeError> for FrameError {
    fn from(error: base64::DecodeError) -> Self {
        Self::Base64(error)
    }
}

pub fn write_frame<W: Write>(
    out: &mut W,
    boot_id: u32,
    sample_rate: u32,
    chunk: &ChunkRef<'_>,
) -> fmt::Result {
    write!(
        out,
        "{MAGIC} {boot_id:08x} {} {sample_rate} {} {} {:08x} ",
        chunk.seq,
        chunk.blocks,
        u8::from(chunk.is_final),
        crc32(chunk.bytes),
    )?;
    base64::encode(chunk.bytes, out)?;
    out.write_char('\n')
}

fn field<'a>(
    parts: &mut impl Iterator<Item = &'a str>,
    name: &'static str,
) -> Result<&'a str, FrameError> {
    parts.next().ok_or(FrameError::MissingField(name))
}

fn number<T: core::str::FromStr>(text: &str, name: &'static str) -> Result<T, FrameError> {
    text.parse().map_err(|_| FrameError::BadField(name))
}

fn hex(text: &str, name: &'static str) -> Result<u32, FrameError> {
    u32::from_str_radix(text, 16).map_err(|_| FrameError::BadField(name))
}

pub fn parse_frame(line: &str) -> Result<(FrameHeader, &str), FrameError> {
    let mut parts = line.trim_end().split(' ');
    if parts.next() != Some(MAGIC) {
        return Err(FrameError::NotAFrame);
    }
    let boot_id = hex(field(&mut parts, "boot_id")?, "boot_id")?;
    let seq = number(field(&mut parts, "seq")?, "seq")?;
    let sample_rate = number(field(&mut parts, "sample_rate")?, "sample_rate")?;
    let blocks = number(field(&mut parts, "blocks")?, "blocks")?;
    let is_final = match field(&mut parts, "final")? {
        "0" => false,
        "1" => true,
        _ => return Err(FrameError::BadField("final")),
    };
    let crc32 = hex(field(&mut parts, "crc32")?, "crc32")?;
    let payload = field(&mut parts, "payload")?;
    if parts.next().is_some() {
        return Err(FrameError::TrailingData);
    }
    Ok((
        FrameHeader {
            boot_id,
            seq,
            sample_rate,
            blocks,
            is_final,
            crc32,
        },
        payload,
    ))
}

pub fn decode_payload(
    header: &FrameHeader,
    payload: &str,
    out: &mut [u8],
) -> Result<usize, FrameError> {
    let expected = usize::from(header.blocks) * BLOCK_BYTES;
    let written = base64::decode(payload, out)?;
    if written != expected {
        return Err(FrameError::PayloadLength {
            expected,
            actual: written,
        });
    }
    let actual = crc32(&out[..written]);
    if actual != header.crc32 {
        return Err(FrameError::Crc {
            expected: header.crc32,
            actual,
        });
    }
    Ok(written)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::adpcm::BLOCK_SAMPLES;
    use crate::chunk::ChunkBuilder;

    fn sample_frame() -> (String, Vec<u8>) {
        let mut builder = ChunkBuilder::<2>::new();
        let samples: Vec<i16> = (0..BLOCK_SAMPLES * 2)
            .map(|n| (n * 7 % 4000) as i16)
            .collect();
        let mut line = String::new();
        let mut bytes = Vec::new();
        builder.push(&samples, |chunk| {
            write_frame(&mut line, 0xDEAD_BEEF, 16_000, &chunk).expect("string writes");
            bytes = chunk.bytes.to_vec();
        });
        (line, bytes)
    }

    #[test]
    fn frame_roundtrips() {
        let (line, bytes) = sample_frame();
        let (header, payload) = parse_frame(&line).expect("parses");
        assert_eq!(header.boot_id, 0xDEAD_BEEF);
        assert_eq!(header.seq, 0);
        assert_eq!(header.sample_rate, 16_000);
        assert_eq!(header.blocks, 2);
        assert!(!header.is_final);
        let mut out = vec![0u8; bytes.len()];
        let written = decode_payload(&header, payload, &mut out).expect("decodes");
        assert_eq!(&out[..written], &bytes[..]);
    }

    #[test]
    fn corrupted_payload_fails_crc() {
        let (line, bytes) = sample_frame();
        let (header, payload) = parse_frame(&line).expect("parses");
        let mut tampered = payload.to_owned();
        tampered.replace_range(8..9, if &payload[8..9] == "A" { "B" } else { "A" });
        let mut out = vec![0u8; bytes.len()];
        assert!(matches!(
            decode_payload(&header, &tampered, &mut out),
            Err(FrameError::Crc { .. })
        ));
    }

    #[test]
    fn rejects_foreign_lines() {
        assert_eq!(
            parse_frame("I (123) boot: hello"),
            Err(FrameError::NotAFrame)
        );
        assert_eq!(
            parse_frame("REC1 00000001 0"),
            Err(FrameError::MissingField("sample_rate"))
        );
        assert_eq!(
            parse_frame("REC1 zz 0 16000 1 0 00000000 AAAA"),
            Err(FrameError::BadField("boot_id"))
        );
    }
}
