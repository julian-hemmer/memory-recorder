# Memory recorder (POC)

A wearable pin records the day; a home server transcribes it (Whisper), classifies each segment as **work** or
**personal**, summarizes it, extracts dated events and answers questions. Everything runs locally, and raw audio
never touches a disk.

The POC answers one question: **is the work/personal classification ≥ 90 % correct on real conversations?**
The web app's 👍/👎, the Stats page and classification runs are built for that.

```
firmware/   ESP32-S3 pin (phase 2)          server/   FastAPI api + worker (Python)
web/        Jinja + HTMX templates           config/   all tunables (base.yaml + machine profiles)
tools/      send_wav.py (PC → server)       docs/     protocol.md (shared by send_wav.py and the firmware)
```

## Setup (laptop, CPU)

```bash
make env                 # .env with random secrets and device tokens
make password            # paste the printed WEB_PASSWORD_HASH=... line into .env
make up                  # builds and starts caddy, api, worker, db, ollama
make ollama-seed         # optional: reuse models already pulled by a host Ollama
make models              # pulls qwen3.5:9b and bge-m3 into the ollama container
make caddy-ca            # exports Caddy's local CA to caddy-root.crt (send_wav.py uses it)
```

Open https://localhost:8443 (import `caddy-root.crt` in the browser, or accept the warning).
Whisper weights are downloaded on the first transcription into the `models` volume.

### Home PC (NVIDIA GPU)

Install the NVIDIA Container Toolkit, then set in `.env`:

```
RECORDER_PROFILE=home-gpu
COMPOSE_FILE=compose.yaml:compose.gpu.yaml
```

and `make up`. With 8 GB of VRAM Whisper and the LLM take turns on the GPU (`gpu.handoff`).
Move labeled transcripts between machines with `make db-dump` / `make db-restore` (text only, no audio).

## Daily use

```bash
make send FILE=~/rec/meeting.m4a SCENARIO=work START=2026-12-08T10:00
make send FILE=~/rec/bar.m4a SCENARIO=personal
make logs                # watch windows being transcribed and segments classified
```

`send_wav.py` sends the file exactly like the pin will: 60 s chunks on `POST /ingest`. Then, in the web app:

1. **Journée**: each segment has a work/personal badge with the model's confidence (dashed when uncertain).
   Click 👍 if it is right, or 👎 and pick the right label (*pas clair* excludes it from the score).
2. **Stats**: accuracy, confusion matrix, per scenario, per recording, confidence calibration, and every error
   with the model's reason and the transcript.
3. Change the prompt or model in `config/base.yaml`, then score it on the same labels:
   ```bash
   make reclassify NAME="v2 définitions" ARGS="--labeled-only"
   ```
   Compare runs on the **Runs** page, then activate the better one (or pass `--activate`).
4. **Demander**: questions about your days. The "now" override lets you ask about a test recording's day as if it
   were that day.

Changed STT or segmenter settings after labeling? Re-send the file with `ARGS=--replace`: labels are carried
over to the new segments that overlap the old ones by ≥ 70 %.

## Configuration

Everything that affects behaviour is in `config/base.yaml`. Machine profiles in `config/profiles/` override it,
and `RECORDER__SECTION__KEY=value` in `.env` overrides both (e.g. `RECORDER__STT__MODEL=small` for a quick dev
loop). Apply with `docker compose restart api worker`. Secrets only live in `.env`.

Benchmarks to fill in the profile comments:

```bash
make bench-stt FILE=~/rec/meeting.m4a ARGS="--models small,medium,large-v3-turbo"
make bench-llm
```

## Privacy guarantees

- Audio lives only in a tmpfs volume mounted with `noswap`, and the api/worker containers cannot use swap
  (`memswap_limit = mem_limit`) or write core dumps. Chunks are deleted as soon as their window is transcribed.
  `make check-no-audio` verifies it.
- No cloud: Whisper, the LLM and embeddings run locally; htmx and CSS are vendored.
- Delete a segment, a recording or any time range from the web app (cascades to transcripts, summaries,
  events, labels and embeddings).
- Phase 1b (speakers): only people who agreed get a named voice profile; only embeddings are stored.

## Tests

```bash
make test     # starts a throwaway Postgres, runs unit tests and the pipeline test with fake Whisper/Ollama
```

## Ingest protocol

See [docs/protocol.md](docs/protocol.md).
