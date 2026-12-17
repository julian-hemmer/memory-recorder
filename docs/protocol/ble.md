# BLE protocol (pin ⇄ relay)

**Protocol version: 1** (draft until the first firmware release; breaking changes bump it).

The pin is a BLE **peripheral** and GATT server. The relay (Linux daemon now, phone app later) is the **central**.
The pin records continuously into a RAM buffer of numbered **chunks**; the relay downloads them, forwards each one
to the server, and only then acknowledges it so the pin can free it. A chunk is lost only when the pin's buffer
overflows (counted in `dropped_chunks`) or the pin loses power.

Reference implementations: `relay/src/relay/protocol.py` (encoding/decoding, used by the relay and its fake pin)
and `firmware/components/ble/` (pin side). Both must follow this document; when they disagree, this document wins
or gets fixed in the same PR.

All integers are **little-endian**. `u8/u16/u32/u64` are unsigned.

## Advertising

| Field | Value |
|---|---|
| Local name | `MemRec-XXXX` (`XXXX` = last 2 bytes of the BLE address, upper-case hex), in the scan response |
| Service UUID | `4d520001-66ae-4c5e-a428-0a139dadbf9c`, in the advertising data (complete list of 128-bit UUIDs) |
| Connectable | yes, one connection at a time |
| Interval | 100 ms for 30 s after boot or disconnect, then 1 s (power: see [power.md](../power.md)) |

The relay finds pins by service UUID, not by name.

## GATT service `4d520001-66ae-4c5e-a428-0a139dadbf9c`

| Characteristic | UUID | Properties | Direction |
|---|---|---|---|
| Control | `4d520002-66ae-4c5e-a428-0a139dadbf9c` | write, indicate | relay → pin requests; pin → relay responses |
| Data | `4d520003-66ae-4c5e-a428-0a139dadbf9c` | notify | pin → relay chunk frames |
| Status | `4d520004-66ae-4c5e-a428-0a139dadbf9c` | read, notify | pin state |

All three require an **encrypted link** once the pin is bonded (see Security); during development the firmware can
be built with `CONFIG_MR_BLE_REQUIRE_ENCRYPTION=n`.

### Connection parameters

The relay requests ATT MTU **247** (minimum accepted: 64), and the pin then asks for LE 2M PHY and data length 251.
Frame sizes below depend on the negotiated MTU: `max_frame = MTU − 3` bytes per notification.

## Status (36 bytes, read or notify)

| Offset | Type | Field |
|---|---|---|
| 0 | u8 | `protocol_version` (= 1) |
| 1 | u8 | `state`: 0 recording, 1 muted, 2 going to sleep |
| 2 | u16 | `battery_mv` (0 = unknown) |
| 4 | u32 | `boot_id` (random at each boot) |
| 8 | u64 | `uptime_ms` (time since boot, when this value was produced) |
| 16 | u32 | `oldest_seq`: oldest chunk still in the buffer (meaningless if `ready_chunks` = 0) |
| 20 | u32 | `newest_seq`: newest complete chunk |
| 24 | u16 | `ready_chunks`: complete chunks waiting for an ACK |
| 26 | u16 | `capacity_chunks`: buffer size in chunks |
| 28 | u32 | `dropped_chunks`: chunks overwritten before being acknowledged, since boot |
| 32 | u8 ×3 | firmware version major, minor, patch |
| 35 | u8 | reserved (0) |

The pin notifies Status when `state` changes, when a chunk completes while the buffer was empty, and at least every
60 s while connected. A relay that reads a `protocol_version` it does not support must disconnect and report it.

## Time

The pin has no wall clock: everything it sends is in **uptime** (milliseconds since boot, from `esp_timer`).
The relay converts: `start_epoch_ms = relay_now_ms − (status.uptime_ms − chunk.start_uptime_ms)`, using the most
recent Status it received (it reads Status right after connecting, then uses notifications). A new `boot_id` means
the pin restarted: uptime starts again from 0 and sequence numbers restart from 0.

## Chunks

A chunk is a run of contiguous audio (default 10 s), encoded with one codec. It is sent as a **32-byte header**
followed by `payload_len` bytes of payload.

| Offset | Type | Field |
|---|---|---|
| 0 | u32 | `boot_id` |
| 4 | u32 | `seq`: 0, 1, 2… per boot, no gaps (a dropped chunk keeps its number) |
| 8 | u64 | `start_uptime_ms` of the first sample |
| 16 | u32 | `n_samples` |
| 20 | u32 | `payload_len` |
| 24 | u8 | `codec`: 0 = `pcm_s16le`, 1 = `ima_adpcm_256` (see [ingest.md](ingest.md#codecs)) |
| 25 | u8 | `flags`: bit 0 `GAP_BEFORE` (audio was lost inside the pin just before this chunk, e.g. an I2S overflow). A chunk dropped from a full buffer is not flagged: it shows up as a missing `seq` |
| 26 | u16 | `sample_rate` (16000) |
| 28 | u32 | `crc32` of the payload (IEEE 802.3, the one in zlib and `esp_rom_crc32_le`) |

## Control requests (write) and responses (indicate)

A request is `u8 opcode` + parameters. Every request gets exactly one response on Control:
`u8 opcode | 0x80`, `u8 status`, then response parameters. Requests are handled in order.

| Status | Meaning |
|---|---|
| 0 `OK` | done |
| 1 `NOT_FOUND` | no chunk matches (GET) or unknown seq (ACK) |
| 2 `BAD_REQUEST` | unknown opcode or wrong length |
| 3 `BUSY` | a transfer is already running; retry after it ends |

| Opcode | Request params | Response params | Effect |
|---|---|---|---|
| `0x10 GET` | `u32 from_seq` | `u32 seq`, `u32 n_frames` | Sends the oldest buffered chunk with `seq ≥ from_seq` on Data, after the response. `NOT_FOUND` if none, `BAD_REQUEST` if the negotiated MTU is below 64. |
| `0x11 ACK` | `u32 seq` | none | Frees that chunk. `NOT_FOUND` if it is not in the buffer (already freed: harmless). |
| `0x20 MUTE` | `u8 on` | none | 1: stop capture (microphone off, chunk in progress closed). 0: resume. |
| `0x21 SLEEP` | `u32 seconds` | none | Deep sleep for that long after the response is sent (1 … 86400). The buffer is lost: ACK everything first. |

### Data frames (notify)

A chunk transfer is `n_frames` notifications. Each one is a 6-byte frame header followed by a slice of
`header (32 bytes) ‖ payload`:

| Offset | Type | Field |
|---|---|---|
| 0 | u32 | `seq` |
| 4 | u16 | `frame_index`: 0 … `n_frames − 1` |
| 6 | bytes | up to `MTU − 3 − 6` bytes of the chunk stream |

Frame 0 therefore starts with the chunk header. The relay reassembles the stream, checks that it got
`32 + payload_len` bytes and that the CRC matches, then forwards the chunk. A missing frame or a bad CRC means the
relay sends `GET` again for the same seq. BLE link-layer retransmission makes losses rare; they happen mostly
on disconnect.

### Typical session

```
relay                                   pin
  connect, MTU 247, (encrypt)  ───────▶
  read Status                  ◀─────── boot_id, uptime, oldest_seq=40, ready=12
  subscribe Control, Data, Status
  GET 40                       ───────▶
                               ◀─────── GET OK seq=40 n_frames=342
                               ◀─────── Data frames 0…341
  (forward to server, 200)
  ACK 40                       ───────▶
                               ◀─────── ACK OK
  GET 41                       ───────▶ …   (the relay may send GET 41 before ACK 40 to pipeline)
  … until GET → NOT_FOUND: wait for a Status notification, then GET again
```

The relay never ACKs a chunk before the server accepted it (`200`, including `dup: true`). The server's `mute`
and `sleep_s` answers are passed on with `MUTE` and `SLEEP`. While the pin is muted there are no chunks, so the relay
asks the server regularly instead (ingest.md, "Asking without a chunk").

## Security

- LE Secure Connections pairing with bonding ("Just Works": the pin has no display or button).
- The pin accepts **new** pairings only during a pairing window: the first 120 s after power-on, or after the
  `pair` console command over USB. Outside the window, only bonded centrals can connect.
- Just Works has no protection against an active attacker during pairing; the short window limits that risk.
  The phone app may add an application-level key later (protocol version 2).

## Versioning

Adding a Status field at the end, a new opcode or a new codec is backward compatible (old relays ignore them).
Changing a layout or a meaning bumps `protocol_version`, and the relay refuses versions it does not know.
