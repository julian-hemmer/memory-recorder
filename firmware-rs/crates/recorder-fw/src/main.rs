#![no_std]
#![no_main]

use esp_backtrace as _;
use esp_hal::rng::Rng;
use esp_hal::system::software_reset;
use esp_hal::uart::{Config as UartConfig, Uart};
use esp_hal::{main, Blocking};
use esp_println::{println, Printer};
use recorder_core::adpcm::BLOCK_BYTES;
use recorder_core::base64;
use recorder_core::chunk::{ChunkBuilder, ChunkRef};
use recorder_core::frame::write_frame;
use recorder_core::link::{parse_command, Command, LineBuffer, MAX_SAMPLES_PER_LINE};
use recorder_core::text::StackWriter;
use recorder_core::SAMPLE_RATE;

esp_bootloader_esp_idf::esp_app_desc!();

const BLOCKS_PER_CHUNK: usize = 8;
const FRAME_CAPACITY: usize = base64::encoded_len(BLOCKS_PER_CHUNK * BLOCK_BYTES) + 96;
const RX_BURST: usize = 64;
const BAUD_RATE: u32 = 921_600;

struct Recorder {
    boot_id: u32,
    builder: ChunkBuilder<BLOCKS_PER_CHUNK>,
    samples: [i16; MAX_SAMPLES_PER_LINE],
    frame: StackWriter<FRAME_CAPACITY>,
}

impl Recorder {
    fn new(boot_id: u32) -> Self {
        Self {
            boot_id,
            builder: ChunkBuilder::new(),
            samples: [0; MAX_SAMPLES_PER_LINE],
            frame: StackWriter::new(),
        }
    }

    fn handle(&mut self, line: &[u8]) -> bool {
        match parse_command(line, &mut self.samples) {
            Ok(Command::Samples(count)) => {
                let Self {
                    boot_id,
                    builder,
                    samples,
                    frame,
                } = self;
                builder.push(&samples[..count], |chunk| emit(*boot_id, frame, &chunk));
                false
            }
            Ok(Command::End) => {
                let Self {
                    boot_id,
                    builder,
                    frame,
                    ..
                } = self;
                builder.finish(|chunk| emit(*boot_id, frame, &chunk));
                true
            }
            Err(error) => {
                println!("ERR {error}");
                false
            }
        }
    }
}

fn emit(boot_id: u32, frame: &mut StackWriter<FRAME_CAPACITY>, chunk: &ChunkRef<'_>) {
    frame.clear();
    match write_frame(frame, boot_id, SAMPLE_RATE, chunk) {
        Ok(()) => Printer::write_bytes(frame.as_bytes()),
        Err(_) => println!("ERR frame does not fit the output buffer"),
    }
}

fn serve(uart: &mut Uart<'_, Blocking>, recorder: &mut Recorder) {
    let mut lines = LineBuffer::new();
    let mut burst = [0u8; RX_BURST];
    loop {
        let Ok(count) = uart.read(&mut burst) else {
            continue;
        };
        for &byte in &burst[..count] {
            match lines.push(byte) {
                Some(Ok(line)) => {
                    if recorder.handle(line) {
                        return;
                    }
                }
                Some(Err(error)) => println!("ERR {error}"),
                None => {}
            }
        }
    }
}

#[main]
fn main() -> ! {
    let peripherals = esp_hal::init(esp_hal::Config::default());
    let boot_id = Rng::new().random();
    let Ok(uart) = Uart::new(
        peripherals.UART0,
        UartConfig::default().with_baudrate(BAUD_RATE),
    ) else {
        software_reset()
    };
    let mut uart = uart.with_rx(peripherals.GPIO44);
    let mut recorder = Recorder::new(boot_id);

    println!("READY recorder-fw {}", env!("CARGO_PKG_VERSION"));
    serve(&mut uart, &mut recorder);
    println!("DONE");
    software_reset()
}
