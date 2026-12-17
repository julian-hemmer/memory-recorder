# Ingest protocol (relay → server)

**Version 1** (draft). One HTTP request per chunk. Every audio source uses it: the Linux relay, the future phone
relay, and test tools that send audio files. The server keeps the body only in its RAM-only spool until the
audio is transcribed.

## Request

```
POST /ingest
Content-Type: application/octet-stream        body = the chunk payload, ≤ ingest.max_chunk_bytes (default 4 MB)
Authorization: Bearer <relay token>           RELAY_TOKENS in the server's .env (relay-id:token, comma-separated)
X-Relay-Id: relay-laptop                      [A-Za-z0-9_-]{1,64}, must match the token
X-Device-Id: pin-a1b2c3                       the pin: "pin-" + last 3 bytes of its BLE address, lower-case hex
X-Boot-Id: 3f9a01c2                           the chunk's boot_id, 8 lower-case hex digits
X-Seq: 40                                     the chunk's seq (decimal)
X-Start-Ms: 1765185600000                     epoch ms of the first sample, computed by the relay (see ble.md, "Time")
X-Codec: ima_adpcm_256                        pcm_s16le | ima_adpcm_256
X-Sample-Rate: 16000
X-Samples: 160085                             n_samples from the chunk header (checked against the body)
X-Gap-Before: 1                               optional: the chunk's GAP_BEFORE flag
```

Optional pin telemetry, copied from the latest Status: `X-Battery-Mv`, `X-Dropped-Chunks`, `X-Buffer-Ready`.

### Codecs

- `pcm_s16le`: raw little-endian 16-bit mono. The body length must be even.
- `ima_adpcm_256`: WAV-compatible IMA ADPCM (the Microsoft "IMA ADPCM" block layout), mono, 256-byte blocks:
  `int16 first sample, u8 step index (0–88), u8 0`, then 252 bytes = 504 4-bit codes, low nibble first,
  so 505 samples per block. The body length must be a multiple of 256. Each block restarts the predictor, so a
  corrupted block does not spread. 10 s ≈ 317 blocks ≈ 81 KB. A chunk closed early has its last block padded with
  zeros: `X-Samples` does not count the padding, so it may be up to 504 below 505 × the number of blocks.

  The encoder is `firmware/components/adpcm`; the decoder is `server/src/recorder/audio/codecs.py`. A server test
  compiles the C encoder and checks that both match bit for bit.

## Response

`200`:

```json
{"accepted": true, "dup": false, "mute": false, "sleep_s": null, "server_time_ms": 1765185660123}
```

- `dup`: this (device, boot, seq) was already received; the retry is acknowledged and ignored. The relay ACKs the
  chunk to the pin in both cases.
- `accepted: false`: the device is muted in the web UI, so the audio was discarded (still ACK it).
- `mute`: desired mute state; the relay sends `MUTE` to the pin when it differs from the pin's Status.
- `sleep_s`: when not null, the relay sends `SLEEP` with that value once (the web UI's "sleep until…").

## Asking without a chunk

A muted pin makes no chunks, so the relay would never learn that it was unmuted. While the pin's Status says muted and
its buffer is empty, the relay asks every 10 s:

```
GET /ingest
Authorization, X-Relay-Id, X-Device-Id        as above, and the optional telemetry
```

`200`: `{"mute": false, "sleep_s": null, "server_time_ms": 1765185660123}`, with the same meaning as above. `401` as
below; after anything else (a server older than this request answers `405`), the relay asks again 10 s later.

## Errors

| Code | Meaning | Relay behaviour |
|---|---|---|
| 400 | bad headers or body (length does not match codec / `X-Samples`) | log, ACK anyway: resending would not help |
| 401 | bad token or relay id | stop forwarding, keep the chunks on the pin, report |
| 413 | body too large | log, ACK |
| 503 + `Retry-After: <s>` | the server is behind (too much audio waiting) | keep the chunk, retry after the delay, do not ACK |
| 5xx, timeout, network error | server unreachable | retry with backoff, do not ACK |

Chunks with the same (device, boot) are put together into transcription windows. Gaps between chunks are fine:
each chunk keeps its own start time.
