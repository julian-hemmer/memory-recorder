# Plan — phases 1 (backend), 1b (speakers) and 2 (firmware capture)

## Status (2026-12-10)

| Milestone | State |
|---|---|
| M0 scaffold, Compose, config profiles, migration | done |
| M1 `/ingest`, tmpfs spool, windows, `tools/send_wav.py` | done, tested |
| M2 Stage A (Whisper, filters, segmenter), `recorder bench-stt` | done; ran on the laptop (large-v3-turbo int8 CPU: model load 60 s, RTF ≈ 0.1 once loaded) |
| M3 Stage B (classify runs, summaries/events, embeddings), `recorder bench-llm` | done; ran on the laptop |
| M4 web app (timeline, 👍/👎, recordings, settings, deletions) | done, tested with TestClient |
| M5 stats, runs, compare, `reclassify`, label carry-over | done, tested |
| M6 `/ask`, `/search` | done, tested with fakes; real-model run pending (home PC) |
| M7 evaluation on real recordings | started 2026-12-10: full-day phone recordings (classes, bar); timeline has a "to label" filter, progress bar and keyboard shortcuts |
| home-gpu profile (CUDA worker, GPU Ollama, VRAM handoff) | run by the user, results "rather good"; numbers not reported yet — see `TEST_HOME_PC.md` |
| Phase 2 | IMA ADPCM encoder in C, bit-exact with the server (tested); rest waits for the board |

Laptop run on 3 synthetic French dialogues (Piper TTS): 7/7 segments got the expected label; the event
"réunion avec Marc cet après-midi à 15 h" was resolved to 2026-12-08 15:00. Issues seen: Whisper heard
"quinze janvier" as "14 janvier"; "samedi soir, vingt heures" was stored as 19:00 — fixed on 2026-12-10 by keeping the time the model writes as
local time and dropping any offset it adds (suspected wrong "+02:00"; not confirmed on the stored row).
Also fixed: `make password` now prints the hash in single quotes (Compose read its `$` as variables, so web login
failed), and `/ingest` answers 503 + Retry-After above `ingest.spool_max_bytes` so a full day sent at once cannot
fill the api's RAM; `send_wav.py` waits and retries.

## Original plan: Memory recorder POC — plan for phase 1 (backend, no hardware) and phase 2 (firmware capture)

## Context
A pin (XIAO ESP32-S3 Sense) will record your day and upload 1-min audio chunks to a home server. The server transcribes, classifies each segment as work or personal, summarizes, indexes, and answers questions. The POC must answer one question: **is the work/personal classification ≥ 90 % correct on real conversations?**
Phase 1 builds the whole backend and the evaluation loop (👍/👎, stats, re-runs) using WAV files from the PC, with a data model that phase 1b (speakers) fills without schema surgery. Phase 2 brings up audio capture on the board when it arrives; the work that needs no hardware starts now.

`/home/yumpty/project/memory-recorder` is empty (not a git repo yet); everything below is new.

## Decisions taken
| Topic | Choice |
|---|---|
| Machines | **Two config profiles.** `laptop-cpu` = this laptop (Core Ultra 9 285H, 30 GB, no NVIDIA) for dev and test WAVs. `home-gpu` = home PC (i9, 32 GB, Quadro RTX 4000 8 GB) for the full-day runs. Same code, selected by `RECORDER_PROFILE` + `compose.gpu.yaml`. |
| Language | French. Whisper `language: fr` (forced), `bge-m3` text embeddings (multilingual), Postgres FTS `french`, prompts written in French, JSON keys in English. |
| Web | FastAPI + Jinja2 + HTMX, server-rendered by the API container. htmx and Pico CSS vendored in `web/static` (no CDN, fully local). |
| LLM | Ollama runs **as a Compose service** on both machines (CPU on the laptop, GPU on the home PC): reproducible, no change to the laptop's host Ollama (which binds to 127.0.0.1). Default model `qwen3.5:9b` with `think: false`; embeddings `bge-m3`. |
| Two LLM calls per segment | `classify` (small JSON: rationale, type, confidence) and `summarize` (importance, summary, facts, events). Same stored fields as the spec's single JSON, but re-running classification after a prompt change only re-runs the short call, and doesn't disturb summaries/events. |
| Classification unit | A **segment** = consecutive Whisper sentences grouped into ~30 s–3 min blocks (split on silence gaps / max length). Whisper sentences are stored as **utterances**; speaker labels (1b) live on utterances, since a segment has several speakers. |

## Repo layout
```
memory-recorder/
  compose.yaml            # caddy, api, worker, db (pgvector/pgvector:pg17), ollama
  compose.gpu.yaml        # home PC override: NVIDIA device for worker + ollama, worker VARIANT=gpu
  Caddyfile  .env.example  Makefile
  config/base.yaml  config/profiles/{laptop-cpu,home-gpu}.yaml
  docs/protocol.md        # ingest protocol, shared by tools/send_wav.py and the firmware
  server/
    pyproject.toml        # uv; extras: worker, gpu, diar (1b)
    Dockerfile            # targets api / worker; ARG VARIANT=cpu|gpu (gpu adds CUDA 12 cuBLAS + cuDNN 9 wheels, as faster-whisper documents)
    alembic/              # migrations
    recorder/
      config.py           # pydantic-settings: base.yaml ← profile yaml ← env RECORDER__SECTION__KEY
      db.py models.py     # SQLAlchemy 2 + psycopg 3 + pgvector
      api/ main.py ingest.py web.py ask.py
      audio/ codecs.py (pcm_s16le, ima_adpcm, in memory) spool.py windows.py
      pipeline/ stage_a.py stt.py segmenter.py stage_b.py llm.py classify.py summarize.py embed.py gpu.py
      eval/ stats.py (pure functions) labels.py (carry-over)
      retrieval.py  cli.py  worker.py
    tests/
  web/templates/  web/static/
  tools/send_wav.py  tools/serial_dump.py   # PEP 723 scripts, run with `uv run`
  firmware/               # phase 2
```

## Runtime architecture
```
PC/pin ──HTTPS──> caddy ──> api (/ingest, web UI, /ask)
                              │ writes chunk + meta (atomic rename)
                              ▼
                     /spool  (shared tmpfs volume, noswap)
                              │
worker: Stage A (needs audio): assemble window → [1b: diarize] → Whisper → utterances → segments → delete audio
        Stage B (text only, DB-driven, retryable): classify → summarize/events → embed
                              │
                           db (Postgres + pgvector)      ollama (LLM + embeddings)
```
- **Audio never touches disk.** Chunks live only in a Docker tmpfs volume (`o: size=2g,noswap` — tmpfs `noswap` exists since Linux 6.4) and in process RAM. `api` and `worker` get `memswap_limit == mem_limit` (cgroup v2 → no swap for these containers), `ulimits: core: 0`, and never log audio. Reason: the laptop has an 8 GB unencrypted `/swap.img`, so plain tmpfs/RAM could otherwise be paged to disk. On the home PC, if it runs Windows/WSL2, set `swap=0` in `.wslconfig`.
- Chunks stay in the spool until their window has been transcribed, so a worker restart loses nothing; a server reboot loses pending audio (accepted, like "no network = lost").
- Stage B works from the DB only: pending work = segments with no classification for the active run / no summary / no embedding for the configured model. Same code path serves `reclassify`.
- **8 GB VRAM** (home PC): Whisper large-v3-turbo (~2 GB) + qwen3.5:9b (~7 GB with context) don't fit together. `gpu.handoff: true` in `home-gpu`: the worker unloads Whisper after Stage A and asks Ollama to unload (`keep_alive: 0`) before Stage A. Ollama runs with `OLLAMA_FLASH_ATTENTION=1`, `OLLAMA_KV_CACHE_TYPE=q8_0`. The benchmark step checks whether a smaller co-resident model is better.

## Central config (`config/base.yaml`, profile files override, env overrides both)
Secrets only in `.env`: `POSTGRES_PASSWORD`, `DEVICE_TOKENS` (`id:token,…`), `WEB_PASSWORD_HASH` (argon2), `SESSION_SECRET`, `HF_TOKEN` (1b one-time model download).
```yaml
app:      { timezone: Europe/Paris, language: fr }
ingest:   { upload_interval_s: 60, max_chunk_bytes: 4000000 }
window:   { length_s: 300, idle_flush_s: 120, max_gap_s: 30 }   # 1b: 300–600
stt:      { model: large-v3-turbo, device: cpu, compute_type: int8, cpu_threads: 12, beam_size: 1,
            language: fr, vad_filter: true, vad_min_silence_ms: 500, word_timestamps: true,
            condition_on_previous_text: false, max_no_speech_prob: 0.6, min_avg_logprob: -1.0,
            hallucination_blocklist: ["Sous-titres réalisés par", "Merci d'avoir regardé", "Amara.org"] }
segmenter: { split_gap_s: 20, max_s: 180, min_s: 15 }
llm:
  base_url: http://ollama:11434
  classify:  { model: qwen3.5:9b, temperature: 0, num_ctx: 4096, think: false,
               context_chars: 600, include_time_hint: false, few_shot: [], prompt: | … }
  summarize: { model: qwen3.5:9b, temperature: 0.2, num_ctx: 8192, think: false, prompt: | … }
  ask:       { model: qwen3.5:9b, num_ctx: 16384, top_k: 8, prompt: | … }
embeddings: { model: bge-m3 }
classification: { drop_personal: false, uncertain_below: 0.6 }
diarization: { enabled: false, pipeline: pyannote/speaker-diarization-community-1, min_speakers: 1, max_speakers: 6,
               embedding_model: speechbrain/spkrec-ecapa-voxceleb }
matching:   { threshold: 0.70, uncertain_below: 0.80, max_embeddings_per_person: 10 }
gpu:        { handoff: false }
worker:     { stage_a_concurrency: 1, llm_concurrency: 1 }
```
`home-gpu.yaml`: `stt.device: cuda`, `compute_type: int8_float16`, `gpu.handoff: true`. Config is read at start (`docker compose restart worker` to apply); the CLI reads it at each run. Each window stores the STT params used, each classification run stores its prompt/model/params.

## Ingest protocol (`docs/protocol.md`) — identical for `send_wav.py` and the firmware
```
POST /ingest   Content-Type: application/octet-stream   (body ≤ 4 MB)
Authorization: Bearer <device token>
X-Device-Id: pin-01            X-Boot-Id: <8 hex, random per boot>     X-Seq: 0,1,2… per boot
X-Start-Ms: <epoch ms of first sample; 0 if clock not synced → server uses arrival − duration>
X-Codec: pcm_s16le | ima_adpcm_256 (WAV-compatible IMA ADPCM, 256-byte blocks = 505 samples)
X-Sample-Rate: 16000           X-Final: 1 (optional: flush the window now)
Optional: X-Battery-Mv, X-Rssi, X-Dropped-Chunks (phases 3–4)
WAV tool only: X-Recording-Label, X-Scenario (work|personal|mixed), X-Source-Sha256
→ 200 {"mute": bool, "sleep_s": int|null, "upload_interval_s": 60, "server_time_ms": …, "dup": bool}
  401 bad token · 413 too large · duplicate (device, boot, seq) → 200 with dup=true (safe retry)
```
If the device is muted when a chunk arrives, the server discards it. `sleep_s` is always finite (the web app offers "sleep until HH:MM"), because without a button only a timer or the tiny on-board RESET can wake the board. A recording = one WAV (phase 1) or one device boot (phase 3).

## Data model (one Alembic migration in phase 1, including the 1b tables)
```sql
devices(id text pk, muted bool, sleep_s int null, last_seen_at, last_battery_mv, last_rssi)
recordings(id, device_id fk, source 'wav'|'device', boot_id, label, source_sha256,
           scenario 'work'|'personal'|'mixed' null, started_at, ended_at, created_at)
windows(id, recording_id fk cascade, start_at, end_at, audio_s, speech_s, status, error,
        stt_model, stt_params jsonb, diar_model null, timings jsonb)
speakers(id, name, kind 'self'|'person'|'unknown', unknown_no int unique null,
         consent bool default false, consent_at, created_at)                          -- used in 1b
speaker_embeddings(id, speaker_id fk cascade, model text, vec vector, context text,
                   quality real, source_window_id fk set null, created_at)            -- used in 1b
segments(id, recording_id fk cascade, window_id fk cascade, start_at, end_at, text, word_count,
         tsv tsvector generated always as (to_tsvector('french', text)) stored,
         type, type_confidence, classification_id fk null,        -- denormalized from active run
         importance, summary, facts jsonb, summary_model, summary_prompt_hash, created_at)
utterances(id, segment_id fk cascade, window_id fk cascade, start_at, end_at, text,
           avg_logprob, no_speech_prob, words jsonb,
           speaker_id fk set null, speaker_confidence, speaker_uncertain bool, diar_label)  -- 1b cols nullable
classification_runs(id, name, model, prompt, prompt_hash, params jsonb, is_active bool, notes, created_at)
           -- partial unique index: one active run
classifications(id, run_id fk cascade, segment_id fk cascade, type, type_confidence, rationale,
                raw jsonb, latency_ms, created_at, unique(run_id, segment_id))
classification_feedback(id, segment_id fk cascade, predicted_type, run_id fk set null,
                        true_type 'work'|'personal'|'unclear', created_at)
           -- view segment_labels = latest feedback row per segment (the ground truth)
events(id, segment_id fk cascade, what, when_text, when_at timestamptz null, created_at)
text_embeddings(segment_id fk cascade, model text, vec vector, primary key(segment_id, model))
ask_log(id, asked_at, now_override, question, answer, cited_segment_ids bigint[], model, latency_ms)
```
Why this avoids migration pain later:
- Vector columns have **no fixed dimension** and every embedding row records its `model`. Changing the text or voice embedding model means re-embedding, not migrating. Searches filter on `model` and do exact scans (fine for a few thousand rows); add a per-model HNSW expression index later if needed.
- Speaker columns and tables exist from day one, and `words` (word timestamps) are kept so 1b can split utterances at speaker changes.
- The ground truth (`classification_feedback`) is independent of runs, so any run can be scored against it.
- Cascades make "delete a segment / a time range / a person" one statement each. Deleting a speaker sets `utterances.speaker_id` to null.
- `unclear` labels (truly mixed, noise) are excluded from accuracy and counted separately.

## Pipeline details
**Window assembler** (`audio/windows.py`): per (device, boot), chunks are concatenated with an **offset map** (concatenated-sample offset → wall-clock time), so gaps from device VAD (phase 4) or lost chunks keep the right timestamps. A window closes at `length_s` of audio, `idle_flush_s` without new chunks, a gap > `max_gap_s`, or `X-Final`.

**Stage A**: decode in memory → [1b `diarize()` hook, a no-op now] → faster-whisper (`fr`, VAD, word timestamps) → drop sentences with high `no_speech_prob`, low `avg_logprob` or blocklisted text (French Whisper hallucinations on noise) → `utterances` → segmenter (split on gap > `split_gap_s` or length > `max_s`, merge pieces < `min_s` into a neighbour) → `segments` → delete the spool files and drop the arrays.

**Stage B classify**: uses the **active run's stored prompt/model** (not the live config), so new segments and re-runs stay comparable. Prompt order: fixed instructions + definitions + few-shot examples first, then the previous segment's last `context_chars` (helps with transitions), then the transcript last. This lets Ollama reuse the cached prefix (a big win on CPU). Ollama structured output (`format` = JSON schema): `{rationale (1 sentence), type: work|personal, confidence: 0–1}`. The first prompt gives explicit definitions you will refine: work = your job, projects, colleagues' tasks, clients, work scheduling, *even at the bar*; personal = friends, family, leisure, health, personal admin, *even at the office*; for mixed segments, the topic taking most of the speaking time; complaints about work count as work, gossip about colleagues' private lives as personal. `include_time_hint` (weekday/hour) is off by default and is a ready-made A/B experiment.

**Stage B summarize**: the prompt gets the recording's local date, weekday, time and timezone, so "cet après-midi à 15 h" becomes an absolute `when_at`. Output `{importance 1–5, summary, facts[], events[{what, when_text, when_iso|null}]}`. ISO values are validated, and naive times are localized to `app.timezone`.

**Embed**: bge-m3 on the segment text → `text_embeddings`.

**drop_personal** (off): when on, personal segments keep only their time range and type ("personal — redacted"); text, utterances and embeddings are deleted.

## Classification evaluation (core of the POC)
- **Timeline card**: time range, work/personal badge with confidence (dashed outline if < `uncertain_below`), importance, summary, transcript expanding into utterance lines (`[14:02] ? : …`, speaker names from 1b), 👍 / 👎. 👎 opens "should be: work · personal · unclear". HTMX swaps the card; it records `predicted_type`, `run_id` and `true_type`.
- **Recordings page**: label, source, scenario tag (editable), window status (pending/done/failed + errors). Scenario comes from `send_wav.py --scenario`.
- **Stats page** (`eval/stats.py`, pure functions, unit-tested), with a run selector (default: active run):
  - labeled / total / unclear counts, and a ≥ 90 % "done" badge;
  - overall accuracy; per-type recall and precision; 2×2 confusion matrix (work→personal, personal→work);
  - **per-scenario table** (work / personal / mixed: n, accuracy, both error directions);
  - **per-recording table** (segment accuracy + majority-vote correctness, for the "9/10 test WAVs" criterion);
  - calibration: accuracy by confidence bucket, to set `uncertain_below`;
  - misclassified list: time, recording, predicted + confidence, true label, the model's rationale, full transcript, link to the timeline.
- **Runs**: a table of all runs scored on the same labeled set (accuracy, per type, n, model, prompt hash, date) with "set active". A compare view lists the segments where two runs disagree, with both rationales.
- **CLI** `docker compose exec worker recorder reclassify --name "v2 définitions" [--model …] [--prompt-file …] [--labeled-only] [--activate]` creates a run from the current config (or the given file), classifies the stored transcripts, and prints the score against the labels.
- **Label carry-over**: `send_wav.py --replace` re-ingests a WAV with the same `source_sha256` (e.g. after changing STT settings, or in 1b to get speaker labels). Labels are copied to new segments that overlap ≥ 70 % with a labeled old one, then the old recording is deleted.

## /ask and search
- Retrieval: question → bge-m3 → pgvector cosine top 20 ∪ `websearch_to_tsquery('french', …)` top 20 → reciprocal-rank fusion → `top_k`. The context also always contains the events with `when_at` on "today" and today's segment summaries (compact, one line each). "Today" is relative to `now`, which a `now=` parameter can override for tests on recorded days.
- Context lines: `[S123 | mar. 8 déc. 14:02–14:05 | work | locuteurs : ?, ?]` + utterance lines. The format already has speaker slots, so 1b only fills names.
- Structured output `{answer, citations: [segment_id]}`. Citations are checked against the context and rendered as chips "14:02–14:05 · speaker · work" linking to the timeline. Every question is logged in `ask_log`.
- Pages: `/ask` chat (HTMX), `/search` (same hybrid search, raw hits).

## Web app pages (phase 1 scope)
`/login` (single user, argon2 hash, signed session cookie, SameSite=Strict) · `/` timeline (day picker, filter all/work/personal, events sidebar, delete segment) · `/recordings` · `/stats` · `/runs` · `/ask` · `/search` · `/settings` (mute toggle, "sleep until…", device last seen/battery, **delete a time range** with a confirmation that shows the counts). `/speakers` comes in 1b. `/ingest` uses device tokens, never the session.

## Phase 1 milestones (in order; each ends with a check)
| # | Work | Done when |
|---|---|---|
| M0 | `git init`, layout, Compose (caddy with `tls internal` on the LAN, api, worker, db, ollama), config loader with profiles, the Alembic migration above, healthchecks, Makefile (`up`, `up-gpu`, `migrate`, `send`, `reclassify`, `bench`, `test`, `db-dump`) | `make up` is healthy, `alembic current` = head, `/healthz` OK |
| M1 | `/ingest` (auth, size cap, dedupe, mute/sleep response, last_seen), tmpfs spool, window assembler + offset map, `tools/send_wav.py` (ffmpeg decode of any phone file → 16 kHz mono s16 → 60 s chunks, same headers as the firmware, `--start`, `--scenario`, `--realtime`, `--replace`) | A 12-min file gives the expected windows; spool is empty afterwards; unit tests for gaps/flush/dedupe pass |
| M2 | Stage A: Whisper wrapper + filters, utterances, segmenter; `recorder bench stt` (RTF per model on a 5-min sample) | Readable French transcript; RTF table for the laptop recorded in `laptop-cpu.yaml` comments |
| M3 | Stage B: Ollama client (structured outputs, keep_alive/unload), classify (initial active run created from config on first start), summarize + events, embed; `recorder bench llm` | Every segment has type/confidence/rationale, summary, events with `when_at`; latency per call measured |
| M4 | Web core: login, timeline + 👍/👎 + correction, recordings page, settings (mute/sleep/delete range), delete segment | One test WAV fully labeled in a few minutes; mute → next `/ingest` response has `mute: true` and the chunk is discarded |
| M5 | Stats page, runs table + compare, `reclassify` CLI, label carry-over | Two runs with different prompts are scored side by side on the same labels |
| M6 | `/ask` + `/search` + chat page | « À quelle heure est la réunion de cet après-midi ? » with `now` = recording day 12:00 gives the right time and cites the segment |
| M7 | Evaluation on real recordings: ≥ 4 meetings, ≥ 4 bar conversations, ≥ 2 mixed, recorded on the phone (get the participants' OK). Label everything, iterate prompt / few-shot / context via runs. Then repeat the corpus on the home PC with `home-gpu` (`make up-gpu`, `make bench`) | **≥ 9/10 recordings and ≥ 90 % of segments correct**, per-scenario table visible; test question answered correctly |

Moving data between machines: `make db-dump` / `db-restore` (text only, no audio), so labels made on one machine can score runs on the other.

## Phase 1b hooks (already in place after phase 1)
Tables/columns above; the `diarize()` hook in Stage A; word timestamps stored; window length configurable; context and timeline already have speaker slots; speaker deletion cascades.
1b then adds:
- pyannote diarization + ECAPA embeddings (GPU on the home PC, `diar` extra; `HF_TOKEN` only for the one-time download, then `HF_HUB_OFFLINE=1`);
- matching in pgvector, "Unknown #N" clusters, a `/speakers` page (name a speaker, record consent, delete a person);
- `recorder enroll` (1–2 min of reading aloud → embeddings only, audio dropped);
- a threshold-tuning CLI on re-sent test WAVs.

Phase-1 recordings cannot get speakers retroactively (no audio is kept): re-send the test WAVs with `--replace` so their labels carry over.

## Phase 2 — firmware capture (ESP-IDF, C)

### Before the board arrives
1. Install ESP-IDF (the latest stable release, pinned in `firmware/README.md`). Also use the `espressif/idf:<same tag>` image so builds are reproducible. Target `esp32s3`.
2. Skeleton that builds:
   ```
   firmware/  CMakeLists.txt  sdkconfig.defaults  partitions.csv  README.md
     main/main.c  main/Kconfig.projbuild        # chunk_s, gain, codec; wifi/server/token in phase 3
     components/capture/   # I2S0 PDM RX
     components/chunks/    # PSRAM chunk pool
     components/adpcm/     # pure C, plus test_host/
     components/led/  components/console/
   ```
   `sdkconfig.defaults`: 8 MB flash (QIO), `CONFIG_SPIRAM=y` + `CONFIG_SPIRAM_MODE_OCT=y` (ESP32-S3R8, octal PSRAM) at 80 MHz, console on USB-Serial-JTAG, `FREERTOS_HZ=1000`. For phase 3, preset `CONFIG_SPIRAM_TRY_ALLOCATE_WIFI_LWIP` and `CONFIG_MBEDTLS_EXTERNAL_MEM_ALLOC`. Keep `sdkconfig` (it will hold the secrets) gitignored.
3. **IMA ADPCM encoder** (WAV-compatible: 4-byte block header + 252 data bytes = 505 samples). It is tested on the PC with `gcc` in `test_host/`: encode a test WAV, decode with the server's `audio/codecs.py` **and** with libsndfile, check that both match and that SNR is acceptable, then transcribe raw vs ADPCM through the pipeline and compare. The same test vector is also compiled into the firmware for an on-device self-test (CRC must equal the host CRC).
4. `tools/serial_dump.py` (pyserial): reads base64 lines with per-frame CRC and writes a WAV. Base64 avoids the console's newline translation corrupting binary data.

### When the board arrives
| Step | Work | Done when |
|---|---|---|
| 2.1 Bring-up | Flash, check 8 MB PSRAM in the boot log / `heap_caps_get_total_size(MALLOC_CAP_SPIRAM)`, LED on GPIO21 (probably active-low: verify), battery charges over USB-C and the board runs from battery. **Keep the Sense expansion board attached** (the PDM mic is on it); only unplug the camera ribbon | Blinky runs on battery; PSRAM reported |
| 2.2 Capture | `i2s_new_channel` on **I2S0** (the only port with PDM→PCM on S3), `i2s_channel_init_pdm_rx_mode`, 16 kHz, 16-bit mono, **CLK GPIO42, DATA GPIO41**. Reader task pinned to core 1, high priority, 20 ms reads (320 samples) into an internal buffer. DC removal / high-pass (the S3 PDM RX hardware filter if the IDF version exposes it, otherwise a one-pole software HPF) + saturating digital gain from Kconfig. `on_recv_q_ovf` callback counts overflows. Stats every 10 s: RMS/peak dBFS, overflows, free internal/PSRAM heap. If the samples are all zero, switch the PDM slot (left/right) | Speech at arm's length peaks around −20…−6 dBFS without clipping; 0 overflows in 10 min |
| 2.3 Chunk pool | N chunk buffers in PSRAM (`heap_caps_malloc(…, MALLOC_CAP_SPIRAM)`): 3 × 60 s raw (1.92 MB each), or ~10 × 60 s ADPCM (480 KB each). Header `{boot_id (esp_random at boot), seq, start_us (esp_timer), start_epoch_ms (0 until phase 3 sync), codec, n_samples, flags}`, mapping 1:1 to the protocol headers. `ready`/`free` FreeRTOS queues; when the consumer stalls, recycle the oldest ready chunk and count the drop | Seq is continuous; stopping the consumer produces counted drops, no crash, stable heap |
| 2.4 Listen + pipeline test | Console commands (`rec`, `dump`, `stat`, `gain`, `mute`, `sleep <s>`, `adpcm selftest`; dev builds only). Dump captures to the PC, listen, then run them through phase 1 with `send_wav.py` and compare to a phone recording of the same scene. Repeat **inside the red case** (the mic port must line up with the case opening) | Transcripts of pin captures are close to the phone's; the case doesn't muffle speech |
| 2.5 ADPCM on device | Encode in the capture task per 505-sample block; codec selectable in Kconfig | On-device self-test CRC matches the host; a dumped ADPCM capture decodes server-side and transcribes like raw |
| 2.6 Mute/sleep/LED states | State machine RECORDING / MUTED (I2S channel disabled, LED off) / SLEEP (`esp_deep_sleep_start` with timer wake only), driven from the console now and by the `/ingest` response in phase 3. LED on only while capturing | Each state transition checked on the board |
| 2.7 Soak + power baseline | 1 h capture on battery with stats logging; measure current with a USB meter if available. Budget: 500 mAh / 9 h ≈ **55 mA average including Wi-Fi bursts**, so capture-only current at 240 vs 80 MHz is the input for phase 4 | 1 h without overflow/drop/leak; numbers recorded in `firmware/README.md` |

### Decisions to make before phase 3 (no impact on phases 1–2)
- **Public endpoint**: Cloudflare Tunnel terminates TLS at Cloudflare, so audio would be readable there. Recommendation: Caddy with a real domain (Let's Encrypt, DNS challenge) + port forwarding, which keeps TLS end-to-end and validates with `esp_crt_bundle`.
- **iPhone hotspot**: the ESP32-S3 is 2.4 GHz only, so turn on "Maximize Compatibility". Test early how the hotspot behaves when the board reconnects every minute (it matters once Wi-Fi is turned off between uploads in phase 4).

## Verification
- `make test`: unit tests for the window assembler (gaps, offset map, flush), segmenter, ADPCM decode (vs libsndfile), stats (confusion matrix, per-scenario, calibration on fixtures), ingest (auth, 413, dedupe, mute discard), LLM output validation with a fake Ollama client, label carry-over.
- End-to-end on the laptop: `make up` → `uv run tools/send_wav.py meeting.m4a --start 2026-12-08T10:00 --scenario work` → windows done in `/recordings`, segments on the timeline → label → `/stats` → `make reclassify NAME=v2` → compare runs → ask the test question with `now` set.
- No audio at rest: after a run, check that the spool is empty, `docker diff api worker` shows no audio files, nothing audio-sized under the Postgres volume, `memory.swap.max` = 0 in the api/worker cgroups, and the spool mount shows `noswap`.
- Same corpus on the home PC with `make up-gpu`: bench numbers recorded; accuracy within noise of the laptop's.
- Phase 2: the "done when" column above, plus `idf.py build` passing in the pinned IDF container.

## Risks to watch
- Laptop CPU throughput: large-v3-turbo int8 + a 9B LLM is batch speed, not real time. That is fine for test WAVs; the bench may switch the laptop to `medium`/`small` for quick dev loops (env override).
- Bar noise → Whisper errors → worse classification. The per-scenario table shows whether errors come from STT or from the prompt (read the misclassified transcripts).
- The LLM's self-reported confidence is poorly calibrated; the calibration table sets `uncertain_below`.
- Changing segmenter or STT settings after labeling requires `--replace` with carry-over; settle them before the big labeling pass.
