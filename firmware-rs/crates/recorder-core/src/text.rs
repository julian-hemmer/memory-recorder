use core::fmt;

#[derive(Debug)]
pub struct StackWriter<const N: usize> {
    bytes: [u8; N],
    len: usize,
}

impl<const N: usize> Default for StackWriter<N> {
    fn default() -> Self {
        Self::new()
    }
}

impl<const N: usize> StackWriter<N> {
    pub const fn new() -> Self {
        Self {
            bytes: [0; N],
            len: 0,
        }
    }

    pub fn clear(&mut self) {
        self.len = 0;
    }

    pub fn as_bytes(&self) -> &[u8] {
        &self.bytes[..self.len]
    }
}

impl<const N: usize> fmt::Write for StackWriter<N> {
    fn write_str(&mut self, text: &str) -> fmt::Result {
        let incoming = text.as_bytes();
        let end = self.len + incoming.len();
        self.bytes
            .get_mut(self.len..end)
            .ok_or(fmt::Error)?
            .copy_from_slice(incoming);
        self.len = end;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use core::fmt::Write;

    #[test]
    fn collects_writes_in_order() {
        let mut writer = StackWriter::<16>::new();
        write!(writer, "ab{}", 12).expect("fits");
        writer.write_char('!').expect("fits");
        assert_eq!(writer.as_bytes(), b"ab12!");
    }

    #[test]
    fn rejects_overflow_without_partial_write() {
        let mut writer = StackWriter::<4>::new();
        writer.write_str("abc").expect("fits");
        assert!(writer.write_str("de").is_err());
        assert_eq!(writer.as_bytes(), b"abc");
    }

    #[test]
    fn clear_allows_reuse() {
        let mut writer = StackWriter::<4>::new();
        writer.write_str("abcd").expect("fits");
        writer.clear();
        writer.write_str("xy").expect("fits");
        assert_eq!(writer.as_bytes(), b"xy");
    }
}
