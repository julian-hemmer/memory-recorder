#![cfg_attr(not(test), no_std)]

pub mod adpcm;
pub mod base64;
pub mod chunk;
pub mod crc;
pub mod frame;
pub mod link;
pub mod source;
pub mod text;

pub const SAMPLE_RATE: u32 = 16_000;
