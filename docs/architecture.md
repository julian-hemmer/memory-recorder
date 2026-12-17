# Architecture

```
┌──────────── pin ────────────┐      BLE       ┌──────── relay ────────┐   HTTPS   ┌──────────────── server (PC) ────────────────┐
│ PDM mic → HPF/gain → ADPCM  │  GATT, chunks  │ download chunks       │  /ingest  │ spool (RAM) → windows → Whisper → diarise   │
│ → chunk ring buffer (PSRAM) │ ─────────────▶ │ forward one by one    │ ────────▶ │ → voice embeddings → speaker matching       │
│ ← ACK frees the chunk       │ ◀───────────── │ ACK after server 200  │ ◀──────── │ → names → summaries/events → text index     │
│ BLE only, Wi-Fi never on    │  MUTE / SLEEP  │ Linux daemon (bleak)  │ mute/sleep│ Postgres + pgvector · Ollama · web UI (HTMX) │
└─────────────────────────────┘                │ later: phone app      │           └─────────────────────────────────────────────┘
                                               └───────────────────────┘
```

## Data flow and guarantees

1. **Capture** (pin): 16 kHz mono from the PDM microphone, high-pass filter and gain, encoded per 505-sample
   block to IMA ADPCM (4:1, 64 kbit/s). Every 10 s the current chunk is closed and added to the buffer.
2. **Buffer** (pin): a ring of chunks in the 8 MB PSRAM (about 16 minutes of ADPCM). A chunk leaves the buffer only
   when the relay ACKs it. When the buffer is full the oldest chunk is overwritten and counted as dropped.
3. **Transfer** ([BLE protocol](protocol/ble.md)): the relay pulls chunks in order, checks their CRC, forwards them,
   and ACKs them after the server's `200`. Nothing is lost when the server or the relay is down: the pin keeps
   buffering until its RAM is full.
4. **Ingest** ([ingest protocol](protocol/ingest.md)): the server deduplicates on (device, boot, seq), stores the
   chunk in a RAM-only spool (tmpfs, `noswap`) and groups chunks into windows of a few minutes.
5. **Transcription and speakers** (worker): faster-whisper (French, word timestamps) and pyannote diarisation on
   each window; one embedding per speaker of the window is matched against known **voices** in pgvector. Unknown voices
   become "Unknown #N" and are clustered across conversations. Then the window's audio is deleted.
6. **Names**: the LLM spots people being addressed or introduced ("Salut Marc", "je te présente Julie"). Each cue
   is evidence for the voice that answers; evidence accumulates across conversations and a name is *suggested*
   above a threshold. The user confirms names in the web UI (and records consent).
7. **Knowledge**: conversations (segments of consecutive speech) get a summary, dated events, and a text embedding.
   Search is hybrid (pgvector + Postgres French full-text, fused by reciprocal rank); `/ask` answers with
   citations to conversations.

## Where data lives

| Data | Where | How long |
|---|---|---|
| Audio | pin PSRAM → relay RAM → server tmpfs spool | until transcribed (minutes) |
| Transcripts, summaries, events | Postgres | until the user deletes them |
| Voice embeddings (not audio) | Postgres (pgvector) | until the person is deleted |
| Secrets (relay tokens, DB password, web password hash) | `.env` / relay config file | |

## Machines

The server code is the same everywhere; machine differences live in config profiles
(`server/config/profiles/`): `laptop-cpu` (development, CPU only) and `home-gpu` (NVIDIA, 8 GB VRAM: Whisper,
pyannote and the LLM take turns on the GPU). See [ADR 0001](adr/0001-monorepo-and-conventions.md) and the other
[decision records](adr/) for the reasons behind these choices.
