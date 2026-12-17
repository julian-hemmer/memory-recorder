# relay

Linux BLE central for the memory-recorder pin (see [ADR 0004](../docs/adr/0004-relay-python-bleak.md)). It
downloads audio chunks from the pin over the [BLE protocol](../docs/protocol/ble.md), forwards each one to the
server with the [ingest protocol](../docs/protocol/ingest.md), and acknowledges it to the pin only after the server
accepted it. A phone app will replace it later with the same protocol.

## Use

Needs Linux with BlueZ and a Bluetooth adapter, and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run relay scan                         # list nearby pins (by service UUID)
uv run relay -v dump ADDRESS chunks/ --count 3   # download 3 chunks into files, ACK each once written
```

`dump` needs a pin that is already bonded to this PC (see the firmware README, "Pairing"). Its files are the chunk
stream of [the BLE protocol](../docs/protocol/ble.md#chunks): 32-byte header, then payload.

### Run the relay

The pin must already be bonded to this PC (see the firmware README, "Pairing"), and the server must be running.
Create `~/.config/memory-recorder/relay.toml`:

```toml
server = "http://127.0.0.1:8000"
relay_id = "relay-laptop"        # as in RELAY_TOKENS in the server's .env
pin = "F4:12:FA:01:02:03"        # from `relay scan`
```

and put the token, the part after `relay-laptop:` in `RELAY_TOKENS`, in a file that only you can read:

```bash
install -m 600 /dev/null ~/.config/memory-recorder/relay.token
nano ~/.config/memory-recorder/relay.token
```

Then:

```bash
uv run relay run       # one log line per chunk; Ctrl+C to stop
uv run relay status    # in another terminal: the pin's last Status, and whether its audio reaches the server
```

- When the pin goes out of range, the relay keeps looking for it and continues where it stopped. The pin keeps the
  last minutes of audio in the meantime; beyond its buffer, the oldest chunks are lost and counted in `relay status`.
- When the server is down or behind, the relay waits and the audio stays on the pin.
- It stops by itself only if the server refuses its token, or if the pin speaks another version of the protocol.
- Only one `relay run` at a time per user. `relay status` exits with 1 when none is running.

### Send an audio file, without a pin

`relay send` plays the part of a pin: it cuts an audio file into 10 s chunks, encodes them like the firmware and sends
them to the server. It needs ffmpeg, but no Bluetooth.

```bash
export RELAY_TOKEN=...                    # this relay's token, from RELAY_TOKENS in the server's .env
uv run relay send meeting.m4a --start 2026-12-15T09:30
```

- `--start` is the time of the first sample, in local time unless it has a UTC offset. Without it, the recording is
  dated as if it had just ended.
- `--codec pcm_s16le` sends uncompressed audio instead of `ima_adpcm_256`.
- `--server`, `--relay-id` and `--device` default to `http://127.0.0.1:8000`, `relay-laptop` and `pin-file`.
- Each run is a new recording. To continue an interrupted one, add the `--start` and `--boot-id` it printed: the server
  ignores the chunks it already has.

It waits and retries while the server is down or behind, and stops if the server refuses a chunk or the device is
muted.

Coming next (see the issues labelled `area:relay`): pairing, a systemd user service.

## Layout

| Module | What |
|---|---|
| `protocol.py` | encoding and decoding of everything in `docs/protocol/ble.md`; the reference implementation |
| `fake_pin.py` | an in-memory pin that follows the protocol, to test the relay (and the server) without hardware |
| `ble.py` | scanning (bleak) |
| `link.py` | `PinLink`: the GATT link to one pin, over BlueZ (`BleakPinLink`) or to the fake pin (`FakePinLink`) |
| `session.py` | `PinSession`: GET → reassemble → hand over → ACK, then MUTE / SLEEP if the server asks (a muted pin: it asks the server), with retries and the protocol version check |
| `forward.py` | `Forwarder`: POSTs each chunk to the server's `/ingest`, with retries; tells the session when to ACK |
| `run.py` | `relay run`: opens a session with the pin again and again, and forwards its chunks |
| `config.py` | reads `relay.toml` and `relay.token` |
| `state.py` | the state file that `relay run` writes and `relay status` shows; the lock that prevents two relays |
| `send.py` | `relay send`: decodes a file with ffmpeg and sends its chunks through `Forwarder` |
| `adpcm.py` | the firmware's ADPCM encoder in Python, for `relay send` |
| `cli.py` | the `relay` command |

## Tests

The tests that need gcc or ffmpeg are skipped without them.

```bash
uv run pytest
uv run mypy
```
