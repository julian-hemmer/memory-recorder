# server

Receives audio chunks from relays ([ingest protocol](../docs/protocol/ingest.md)), transcribes them, separates and
recognises speakers, summarises conversations and serves the web UI (`../web`). See
[docs/architecture.md](../docs/architecture.md).

## Develop

Needs [uv](https://docs.astral.sh/uv/) and gcc (one test compiles the firmware's ADPCM encoder).

```bash
uv sync
uv run pytest
uv run mypy
uv run uvicorn recorder.api.main:app --reload     # http://localhost:8000
```

Or the whole stack with Docker from the repository root: `cp .env.example .env`, edit it, `docker compose up --build`.

## Configuration

Every tunable is in [`config/base.yaml`](config/base.yaml). Machine profiles in `config/profiles/` override it
(`RECORDER_PROFILE=laptop-cpu` or `home-gpu`), and `RECORDER__SECTION__KEY=value` environment variables override
both. Secrets (`DATABASE_URL`, `RELAY_TOKENS`) only come from the environment.

## Layout

| Path | What |
|---|---|
| `src/recorder/config.py` | configuration loader (base → profile → environment) |
| `src/recorder/api/` | FastAPI app: web UI, `/healthz`, next `/ingest` |
| `src/recorder/audio/codecs.py` | in-memory decoders (`pcm_s16le`, `ima_adpcm_256`) |
| `tests/` | unit tests; `test_firmware_adpcm.py` checks the C encoder against the Python decoder bit for bit |
