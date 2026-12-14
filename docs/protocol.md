# Ingest protocol

One protocol for everything that sends audio: `tools/send_wav.py` (phase 1) and the pin's firmware (phase 3).
The server keeps the body only in its tmpfs spool (RAM) until the window it belongs to is transcribed.

## Request

```
POST /ingest
Content-Type: application/octet-stream          body ≤ ingest.max_chunk_bytes (default 4 MB)
Authorization: Bearer <device token>            DEVICE_TOKENS in .env, one token per device id
X-Device-Id: pin-01                             [A-Za-z0-9_-]{1,64}
X-Boot-Id: 3f9a01c2                             random per boot (or per uploaded file); same charset
X-Seq: 0                                        0, 1, 2… within a boot
X-Start-Ms: 1765185600000                       epoch ms of the chunk's first sample; 0 = clock not synced
X-Codec: pcm_s16le | ima_adpcm_256
X-Sample-Rate: 16000
X-Final: 1                                      optional: last chunk, flush the window now (end of file, deep sleep)
```

Optional device telemetry (phases 3–4): `X-Battery-Mv`, `X-Rssi`, `X-Dropped-Chunks` (chunks lost on the device since boot).

Only for `send_wav.py`: `X-Recording-Label`, `X-Scenario` (`work` | `personal` | `mixed`), `X-Source-Sha256`
(hash of the source file; marks the recording as source `wav`), `X-Replace: 1` (replace the latest earlier
recording with the same hash once this one is transcribed, carrying the labels over).

### Codecs

- `pcm_s16le`: raw little-endian 16-bit mono. Body length must be even. 60 s = 1 920 000 bytes.
- `ima_adpcm_256`: WAV-compatible IMA ADPCM (the Microsoft "IMA ADPCM" block layout), mono, 256-byte blocks:
  `int16 first sample, uint8 step index (0–88), uint8 0` then 252 bytes = 504 4-bit codes, low nibble first,
  so 505 samples per block. Body length must be a multiple of 256. Each block restarts the predictor, so a
  corrupted block does not spread. 60 s ≈ 1901 blocks ≈ 487 KB.

### Time

If `X-Start-Ms` is 0 the server uses `arrival time − chunk duration`. Chunks are concatenated per (device, boot)
into windows; gaps between chunks are fine (the server keeps each chunk's own start time).

## Response

`200`:

```json
{"mute": false, "sleep_s": null, "upload_interval_s": 60, "server_time_ms": 1765185660123, "dup": false, "accepted": true}
```

- `mute`: the web app muted the device. Stop capturing (LED off) and keep polling with empty requests
  (no body, no `X-Final`) to learn when it is unmuted. While muted the server discards any audio it receives
  (`accepted: false`).
- `sleep_s`: deep sleep for this many seconds (always finite: without a button only the timer can wake the pin).
  Delivered once.
- `upload_interval_s`: how often to upload (server-side config).
- `server_time_ms`: lets the device set its clock without SNTP.
- `dup`: this (device, boot, seq) was already received; the retry is acknowledged and ignored.

Errors: `400` bad headers/body, `401` bad token, `413` body too large, `507` spool full.
`503` + `Retry-After: <s>`: the server is behind (too much audio waiting for transcription). Nothing was stored:
keep the chunk and resend the same (boot, seq) after that delay.
An empty body without `X-Final` is a poll: it only returns the state above. An empty body with `X-Final: 1`
flushes the current window.
