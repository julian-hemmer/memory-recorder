use std::io::{BufRead, BufReader};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::mpsc::{self, Receiver};
use std::thread;

use anyhow::{anyhow, bail, Context, Result};

pub const BINARY_NAME: &str = "qemu-system-xtensa";
pub const IMAGE_NAME: &str = "recorder-fw.bin";

fn home() -> Option<PathBuf> {
    std::env::var_os("HOME").map(PathBuf::from)
}

fn on_path(name: &str) -> Option<PathBuf> {
    let path = std::env::var_os("PATH")?;
    std::env::split_paths(&path)
        .map(|dir| dir.join(name))
        .find(|candidate| candidate.is_file())
}

pub fn locate_binary(explicit: Option<&Path>) -> Result<PathBuf> {
    if let Some(path) = explicit {
        return Ok(path.to_owned());
    }
    if let Some(path) = std::env::var_os("RECORDER_QEMU") {
        return Ok(PathBuf::from(path));
    }
    let managed = home().map(|home| home.join(".local/opt/esp-qemu/qemu/bin").join(BINARY_NAME));
    if let Some(path) = managed.filter(|path| path.is_file()) {
        return Ok(path);
    }
    on_path(BINARY_NAME)
        .ok_or_else(|| anyhow!("{BINARY_NAME} not found, run ./install.sh from firmware-rs"))
}

pub fn locate_image(explicit: Option<&Path>) -> Result<PathBuf> {
    if let Some(path) = explicit {
        return Ok(path.to_owned());
    }
    if let Some(path) = std::env::var_os("RECORDER_IMAGE") {
        return Ok(PathBuf::from(path));
    }
    let mut starts = vec![std::env::current_dir().ok()];
    starts.push(std::env::current_exe().ok());
    for start in starts.into_iter().flatten() {
        for dir in start.ancestors() {
            for relative in [
                Path::new("firmware-rs/build").join(IMAGE_NAME),
                Path::new("build").join(IMAGE_NAME),
            ] {
                let candidate = dir.join(relative);
                if candidate.is_file() {
                    return Ok(candidate);
                }
            }
        }
    }
    bail!("firmware image {IMAGE_NAME} not found, run `make image` in firmware-rs")
}

#[derive(Debug)]
pub struct Qemu {
    child: Child,
    stdin: Option<ChildStdin>,
    lines: Receiver<String>,
}

impl Qemu {
    pub fn spawn(binary: &Path, image: &Path) -> Result<Self> {
        let mut child = Command::new(binary)
            .args([
                "-machine", "esp32s3", "-display", "none", "-monitor", "none",
            ])
            .args(["-serial", "stdio", "-no-reboot", "-drive"])
            .arg(format!("file={},if=mtd,format=raw", image.display()))
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .with_context(|| format!("starting {}", binary.display()))?;
        let stdout = child
            .stdout
            .take()
            .ok_or_else(|| anyhow!("QEMU stdout is not piped"))?;
        let stdin = child.stdin.take();
        let (sender, lines) = mpsc::channel();
        thread::spawn(move || {
            for line in BufReader::new(stdout).split(b'\n').map_while(Result::ok) {
                let text = String::from_utf8_lossy(&line)
                    .trim_end_matches('\r')
                    .to_owned();
                if sender.send(text).is_err() {
                    break;
                }
            }
        });
        Ok(Self {
            child,
            stdin,
            lines,
        })
    }

    pub fn lines(&self) -> &Receiver<String> {
        &self.lines
    }

    pub fn send(&mut self, text: &str) -> Result<()> {
        use std::io::Write;
        let stdin = self
            .stdin
            .as_mut()
            .ok_or_else(|| anyhow!("QEMU stdin already closed"))?;
        stdin
            .write_all(text.as_bytes())
            .and_then(|()| stdin.flush())
            .context("writing to the emulated UART")
    }

    pub fn has_exited(&mut self) -> Result<bool> {
        Ok(self.child.try_wait()?.is_some())
    }

    pub fn kill(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

impl Drop for Qemu {
    fn drop(&mut self) {
        self.kill();
    }
}
