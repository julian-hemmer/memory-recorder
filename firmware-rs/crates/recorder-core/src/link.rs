use core::fmt::{self, Write};

use crate::base64::{self, DecodeError};

pub const MIC_PREFIX: &str = "MIC1 ";
pub const END_COMMAND: &str = "END";
pub const MAX_SAMPLES_PER_LINE: usize = 480;
pub const MAX_LINE_BYTES: usize = MIC_PREFIX.len() + base64::encoded_len(MAX_SAMPLES_PER_LINE * 2);

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Command {
    Samples(usize),
    End,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum LinkError {
    LineTooLong,
    Unrecognized,
    OddPayload,
    Base64(DecodeError),
}

impl fmt::Display for LinkError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::LineTooLong => f.write_str("input line exceeds the maximum length"),
            Self::Unrecognized => f.write_str("input line is not a known command"),
            Self::OddPayload => f.write_str("audio payload is not a whole number of samples"),
            Self::Base64(error) => write!(f, "{error}"),
        }
    }
}

impl core::error::Error for LinkError {}

impl From<DecodeError> for LinkError {
    fn from(error: DecodeError) -> Self {
        Self::Base64(error)
    }
}

pub fn parse_command(
    line: &[u8],
    samples: &mut [i16; MAX_SAMPLES_PER_LINE],
) -> Result<Command, LinkError> {
    let text = core::str::from_utf8(line).map_err(|_| LinkError::Unrecognized)?;
    if text == END_COMMAND {
        return Ok(Command::End);
    }
    let payload = text
        .strip_prefix(MIC_PREFIX)
        .ok_or(LinkError::Unrecognized)?;
    let mut bytes = [0u8; MAX_SAMPLES_PER_LINE * 2];
    let written = base64::decode(payload, &mut bytes)?;
    if written % 2 != 0 {
        return Err(LinkError::OddPayload);
    }
    for (slot, pair) in samples.iter_mut().zip(bytes[..written].chunks_exact(2)) {
        *slot = i16::from_le_bytes([pair[0], pair[1]]);
    }
    Ok(Command::Samples(written / 2))
}

pub fn write_mic_message<W: Write>(out: &mut W, samples: &[i16]) -> fmt::Result {
    let count = samples.len().min(MAX_SAMPLES_PER_LINE);
    let mut bytes = [0u8; MAX_SAMPLES_PER_LINE * 2];
    for (target, sample) in bytes.chunks_exact_mut(2).zip(&samples[..count]) {
        target.copy_from_slice(&sample.to_le_bytes());
    }
    out.write_str(MIC_PREFIX)?;
    base64::encode(&bytes[..count * 2], out)?;
    out.write_char('\n')
}

#[derive(Debug)]
pub struct LineBuffer {
    bytes: [u8; MAX_LINE_BYTES],
    len: usize,
    overflowed: bool,
}

impl Default for LineBuffer {
    fn default() -> Self {
        Self::new()
    }
}

impl LineBuffer {
    pub const fn new() -> Self {
        Self {
            bytes: [0; MAX_LINE_BYTES],
            len: 0,
            overflowed: false,
        }
    }

    pub fn push(&mut self, byte: u8) -> Option<Result<&[u8], LinkError>> {
        match byte {
            b'\r' => None,
            b'\n' => {
                let length = self.len;
                let overflowed = self.overflowed;
                self.len = 0;
                self.overflowed = false;
                if overflowed {
                    Some(Err(LinkError::LineTooLong))
                } else if length == 0 {
                    None
                } else {
                    Some(Ok(&self.bytes[..length]))
                }
            }
            _ => {
                if self.len < MAX_LINE_BYTES {
                    self.bytes[self.len] = byte;
                    self.len += 1;
                } else {
                    self.overflowed = true;
                }
                None
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn feed(buffer: &mut LineBuffer, text: &[u8]) -> Vec<Result<Vec<u8>, LinkError>> {
        text.iter()
            .filter_map(|&byte| buffer.push(byte).map(|r| r.map(<[u8]>::to_vec)))
            .collect()
    }

    #[test]
    fn mic_message_roundtrips() {
        let samples: Vec<i16> = (0..320).map(|n| (n * 97 - 15_000) as i16).collect();
        let mut message = String::new();
        write_mic_message(&mut message, &samples).expect("string writes");
        let mut buffer = LineBuffer::new();
        let lines = feed(&mut buffer, message.as_bytes());
        assert_eq!(lines.len(), 1);
        let line = lines[0].clone().expect("complete line");
        let mut decoded = [0i16; MAX_SAMPLES_PER_LINE];
        assert_eq!(
            parse_command(&line, &mut decoded),
            Ok(Command::Samples(320))
        );
        assert_eq!(&decoded[..320], &samples[..]);
    }

    #[test]
    fn end_command_is_recognised() {
        let mut decoded = [0i16; MAX_SAMPLES_PER_LINE];
        assert_eq!(parse_command(b"END", &mut decoded), Ok(Command::End));
    }

    #[test]
    fn garbage_is_rejected() {
        let mut decoded = [0i16; MAX_SAMPLES_PER_LINE];
        assert_eq!(
            parse_command(b"hello", &mut decoded),
            Err(LinkError::Unrecognized)
        );
        assert_eq!(
            parse_command(b"MIC1 QUJ", &mut decoded),
            Err(LinkError::Base64(DecodeError::InvalidLength))
        );
        assert_eq!(
            parse_command(b"MIC1 QUJD", &mut decoded),
            Err(LinkError::OddPayload)
        );
    }

    #[test]
    fn overlong_lines_are_reported_then_recovered() {
        let mut buffer = LineBuffer::new();
        let mut input = vec![b'A'; MAX_LINE_BYTES + 10];
        input.push(b'\n');
        input.extend_from_slice(b"END\r\n");
        let lines = feed(&mut buffer, &input);
        assert_eq!(lines[0], Err(LinkError::LineTooLong));
        assert_eq!(lines[1], Ok(b"END".to_vec()));
    }

    #[test]
    fn blank_lines_are_ignored() {
        let mut buffer = LineBuffer::new();
        let lines = feed(&mut buffer, b"\n\r\n");
        assert_eq!(lines, Vec::<Result<Vec<u8>, LinkError>>::new());
    }
}
