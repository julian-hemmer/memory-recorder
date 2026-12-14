use crate::adpcm::{Encoder, BLOCK_BYTES, BLOCK_SAMPLES};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ChunkRef<'a> {
    pub seq: u32,
    pub blocks: usize,
    pub is_final: bool,
    pub bytes: &'a [u8],
}

#[derive(Debug)]
pub struct ChunkBuilder<const BLOCKS: usize> {
    encoder: Encoder,
    pcm: [i16; BLOCK_SAMPLES],
    pcm_len: usize,
    blocks: [[u8; BLOCK_BYTES]; BLOCKS],
    block_len: usize,
    seq: u32,
}

impl<const BLOCKS: usize> Default for ChunkBuilder<BLOCKS> {
    fn default() -> Self {
        Self::new()
    }
}

impl<const BLOCKS: usize> ChunkBuilder<BLOCKS> {
    const NON_EMPTY: () = assert!(BLOCKS > 0);

    pub const fn new() -> Self {
        let () = Self::NON_EMPTY;
        Self {
            encoder: Encoder::new(),
            pcm: [0; BLOCK_SAMPLES],
            pcm_len: 0,
            blocks: [[0; BLOCK_BYTES]; BLOCKS],
            block_len: 0,
            seq: 0,
        }
    }

    pub const fn next_seq(&self) -> u32 {
        self.seq
    }

    pub fn push(&mut self, mut samples: &[i16], mut emit: impl FnMut(ChunkRef<'_>)) {
        while !samples.is_empty() {
            let take = (BLOCK_SAMPLES - self.pcm_len).min(samples.len());
            self.pcm[self.pcm_len..self.pcm_len + take].copy_from_slice(&samples[..take]);
            self.pcm_len += take;
            samples = &samples[take..];
            if self.pcm_len == BLOCK_SAMPLES {
                self.seal_block();
                if self.block_len == BLOCKS {
                    self.emit_chunk(false, &mut emit);
                }
            }
        }
    }

    pub fn finish(&mut self, mut emit: impl FnMut(ChunkRef<'_>)) {
        if self.pcm_len > 0 {
            let pad = self.pcm[self.pcm_len - 1];
            self.pcm[self.pcm_len..].fill(pad);
            self.seal_block();
        }
        if self.block_len > 0 {
            self.emit_chunk(true, &mut emit);
        }
    }

    fn seal_block(&mut self) {
        self.encoder
            .encode_block(&self.pcm, &mut self.blocks[self.block_len]);
        self.pcm_len = 0;
        self.block_len += 1;
    }

    fn emit_chunk(&mut self, is_final: bool, emit: &mut impl FnMut(ChunkRef<'_>)) {
        emit(ChunkRef {
            seq: self.seq,
            blocks: self.block_len,
            is_final,
            bytes: self.blocks[..self.block_len].as_flattened(),
        });
        self.seq += 1;
        self.block_len = 0;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn collect<const B: usize>(
        builder: &mut ChunkBuilder<B>,
        samples: &[i16],
        out: &mut Vec<(u32, usize, bool, Vec<u8>)>,
    ) {
        builder.push(samples, |chunk| {
            out.push((
                chunk.seq,
                chunk.blocks,
                chunk.is_final,
                chunk.bytes.to_vec(),
            ));
        });
    }

    #[test]
    fn emits_a_chunk_every_n_blocks() {
        let mut builder = ChunkBuilder::<4>::new();
        let mut chunks = Vec::new();
        collect(&mut builder, &vec![100i16; BLOCK_SAMPLES * 9], &mut chunks);
        assert_eq!(chunks.len(), 2);
        assert_eq!(chunks[0].0, 0);
        assert_eq!(chunks[1].0, 1);
        assert!(chunks.iter().all(|c| c.1 == 4 && !c.2));
        assert!(chunks.iter().all(|c| c.3.len() == 4 * BLOCK_BYTES));
    }

    #[test]
    fn accepts_samples_in_arbitrary_slices() {
        let samples: Vec<i16> = (0..BLOCK_SAMPLES * 8).map(|n| (n % 3000) as i16).collect();
        let mut whole = ChunkBuilder::<4>::new();
        let mut split = ChunkBuilder::<4>::new();
        let mut a = Vec::new();
        let mut b = Vec::new();
        collect(&mut whole, &samples, &mut a);
        for piece in samples.chunks(137) {
            collect(&mut split, piece, &mut b);
        }
        assert_eq!(a, b);
    }

    #[test]
    fn finish_flushes_a_padded_final_chunk() {
        let mut builder = ChunkBuilder::<4>::new();
        let mut chunks = Vec::new();
        collect(
            &mut builder,
            &vec![7i16; BLOCK_SAMPLES * 5 + 10],
            &mut chunks,
        );
        builder.finish(|chunk| {
            chunks.push((
                chunk.seq,
                chunk.blocks,
                chunk.is_final,
                chunk.bytes.to_vec(),
            ));
        });
        assert_eq!(chunks.len(), 2);
        assert_eq!(chunks[1].1, 2);
        assert!(chunks[1].2);
    }

    #[test]
    fn finish_without_pending_audio_emits_nothing() {
        let mut builder = ChunkBuilder::<4>::new();
        let mut count = 0;
        builder.finish(|_| count += 1);
        assert_eq!(count, 0);
    }
}
