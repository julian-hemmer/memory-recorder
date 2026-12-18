# server

Receives audio chunks from relays ([ingest protocol](../docs/protocol/ingest.md)), transcribes them, separates and
recognises speakers, summarises conversations and serves the web UI (`../web`). See
[docs/architecture.md](../docs/architecture.md).

## Develop

Needs [uv](https://docs.astral.sh/uv/), gcc (one test compiles the firmware's ADPCM encoder) and Docker (the database
tests start a throwaway PostgreSQL; set `TEST_DATABASE_URL` to use your own instead).

```bash
uv sync
uv run pytest
uv run mypy
uv run uvicorn recorder.api.main:app --reload     # http://localhost:8000
```

Or the whole stack with Docker from the repository root: `cp .env.example .env`, edit it, `docker compose up --build`.

The transcription worker is a second process, with its own dependencies. Both must see the same spool:

```bash
export RECORDER__INGEST__SPOOL_DIR=/dev/shm/recorder-spool     # RAM, never a directory on a disk
uv run --extra worker --extra cpu python -m recorder.worker    # downloads the models the first time
```

To send it audio without a pin, use [`relay send`](../relay/README.md#send-an-audio-file-without-a-pin).

## Configuration

Every tunable is in [`config/base.yaml`](config/base.yaml). Machine profiles in `config/profiles/` override it
(`RECORDER_PROFILE=laptop-cpu` or `home-gpu`), and `RECORDER__SECTION__KEY=value` environment variables override
both. Secrets (`DATABASE_URL`, `RELAY_TOKENS`, `WEB_PASSWORD_HASH`, `SESSION_SECRET`) only come from the
environment.

### Web UI login

The web UI has one user. Every page asks for the password except `/healthz` and the static files; `/ingest` only
accepts relay tokens. Make the password's hash, then put the line it prints in `.env`:

```bash
uv run python -m recorder.passwd      # in server/; asks twice, at least 12 characters
openssl rand -hex 32                  # a value for SESSION_SECRET
```

The cookie is `HttpOnly` and `SameSite=Strict`, and lasts 30 days (`web.session_days`). It only holds a random session
id, signed with `SESSION_SECRET`; the session itself is a row of `web_sessions`, so the server can end it:

- **Logout** deletes the row: a copy of the cookie stops working too.
- **A new password** (a new `WEB_PASSWORD_HASH`) ends every session opened with the old one.
- **Everybody out**, for example after losing a laptop: `docker compose exec server recorder sessions revoke`.

`Secure` is added to the cookie when the request came over HTTPS (`web.cookie_secure: auto`), or always/never with
`always`/`never`. Behind a reverse proxy that ends HTTPS, the server only sees HTTP unless uvicorn trusts the proxy:
set `FORWARDED_ALLOW_IPS` in `.env` to the proxy's address (it also makes the visitor's address the real one, see
below), or set `WEB_COOKIE_SECURE=always`. The `X-Forwarded-Proto` header alone is ignored, since anyone can send it.

Guessing the password is slowed down, never blocked outright: per visitor address, 5 attempts in 5 minutes are free
(`web.free_login_attempts`, `web.login_window_s`), then each wait grows (1 s, 2 s, 4 s… up to `web.max_login_delay_s`,
30 s), attempts of one address are served one after the other, and one that would wait more than
`web.max_login_wait_s` (120 s) gets a 429. The right password gets in after the wait, so a stranger who keeps trying
makes the owner wait, but does not lock them out. Without `FORWARDED_ALLOW_IPS`, every visitor of a proxy is the same
address, so strangers and the owner share that wait. Without `WEB_PASSWORD_HASH`, nobody can log in.

### Words that Whisper gets wrong

Whisper writes what it finds likely, so an acronym, a name or slang can come out as a known word that sounds alike
("IP" for "EIP"). List those words in `.env`, then run `docker compose up -d worker`:

```bash
STT_VOCABULARY=[EIP, ESP32, claqué au sol]
```

This is a hint, not a rule. Only add words that come out wrong: a long list is cut, and can make Whisper write a listed
word that was not said. It only applies to new audio, since the audio is deleted once transcribed.

### Who speaks

pyannote finds who speaks when in each window, and utterances are cut where the speaker changes. Its model is free, but
its authors want to know who downloads it:

1. Accept the conditions of
   [speaker-diarization-community-1](https://huggingface.co/pyannote/speaker-diarization-community-1) on Hugging Face.
2. Create an [access token](https://huggingface.co/settings/tokens) of type "Read", and put it in `.env` as `HF_TOKEN`.

The token is only used for the first download; after that the worker does not contact Hugging Face for this model.
pyannote's usage statistics are turned off. Without the model, transcription goes on without speakers, and the worker
logs the reason. To turn this step off: `RECORDER__DIARIZATION__ENABLED=false`.

On a CPU this takes about as long as Whisper (on the development laptop: 1 min for 4 min of audio). Set
`diarization.cpu_threads` to the number of fast cores: with slower ones added, it took twice as long.

### The same person, from one window to the next

Each speaker is compared with the voices already heard. Someone who resembles none of them becomes "Unknown #N", and is
recognised the next time. Name them, merge them or delete them on the "Voix" page of the web UI, or with a command:

```bash
docker compose exec worker recorder voices list
docker compose exec worker recorder voices merge 3 8     # 3 and 8 are the same person: 8 becomes part of 3, for good
docker compose exec worker recorder voices name 3 Marc   # or --remove
```

### Your own voice

Record yourself alone reading any text aloud for 1 to 2 minutes, on your phone or your computer, then:

```bash
docker compose exec -T worker recorder voices enroll - < me.m4a
```

Your voice becomes "me". If it was already heard as "Unknown #N", that voice becomes "me", with what it said. Run it
again to replace the enrollment. The recording is only read into memory: keep or delete the file as you wish. It is
refused if someone else speaks in it, or with less than 30 s of speech.

When one person gets several voices, lower `speakers.match_threshold`; when two people share one, raise it. To see what
a value does, record a few people (one subfolder each, several recordings in each: wav, flac, m4a, mp3, ogg…) and run:

```bash
uv run --extra worker --extra cpu recorder voices tune path/to/folder
```

It mixes them into conversations, has pyannote analyse them, and prints for each threshold how often people are
recognised, or taken for someone else. Nothing is written to the database. On a CPU, count 25 s per conversation.

The default, 0.65, comes from 26 people of [Mini LibriSpeech](https://www.openslr.org/31/) (English, read aloud). Two
recordings of one person scored above 0.64 in 99% of cases, even with noise and echo added; two people scored below 0.48
in 99% of cases, 0.64 at most. Between the two, it leans towards creating a voice too many, which `merge` repairs, while
two people mixed into one voice cannot be separated again. Use real recordings: voices from one speech synthesiser
resemble each other far more than people do.

### Names heard in conversations

Once a conversation is over (no speech for `conversation.gap_s`), the language model (`llm:`, Qwen through the `ollama`
service) reads it for names: "Salut Marc", "je te présente Julie", "moi c'est Karim". The name goes to the voice that
answers, or to the speaker for "moi c'est Karim". From `speakers.name_min_evidence` such cues (3), the voice's page
asks "Est-ce Marc ?": yes names the voice, no means that name is not suggested for it again. A name is never given
without that yes. `recorder voices list` shows the suggestions too.

The worker does this only when no audio waits to be transcribed, the most recent conversations first. A conversation
that grows later is read again. The first time, the model is pulled into Ollama (6.6 GB), and the conversations
recorded before are read too. On a CPU, count 15 s to a minute per conversation; set `speakers.suggest_names: false` to
turn it off.

To check a model on the synthetic dialogues of `tests/name_dialogues.py`:

```bash
RECORDER_TEST_OLLAMA=http://localhost:11434 uv run pytest tests/test_names_llm.py
```

## Database

PostgreSQL with pgvector, SQLAlchemy 2 and Alembic. Apply the schema with `uv run alembic upgrade head` (it reads
`DATABASE_URL`). Schema, conventions, deletion rules, search indexes and the migration workflow are in
[docs/database.md](../docs/database.md).

## Layout

| Path | What |
|---|---|
| `src/recorder/config.py` | configuration loader (base → profile → environment) |
| `src/recorder/db/` | SQLAlchemy models (`models/`), engine and session helpers |
| `migrations/`, `alembic.ini` | Alembic environment and versions |
| `src/recorder/api/` | FastAPI app: web UI, `/healthz`, `/ingest` |
| `src/recorder/ingest.py` | stores a chunk: device state, deduplication, spool |
| `src/recorder/timeline.py` | the conversations of a day and their transcripts, for the web UI |
| `src/recorder/people.py` | the voices as the web UI shows them (`/voices`), and naming, consent, merging, deleting them, and answering name suggestions |
| `src/recorder/cli.py` | the `recorder` command: `recorder voices list`, `name`, `merge`, `enroll`, `tune` |
| `src/recorder/worker.py` | the worker process: `python -m recorder.worker` |
| `src/recorder/pipeline/transcription.py` | windows from the spool to utterances: plan, claim, transcribe, retry, delete the audio |
| `src/recorder/pipeline/diarization.py` | pyannote: who speaks when; cuts sentences where the speaker changes |
| `src/recorder/pipeline/voices.py` | recognises speakers across windows, creates and merges voices |
| `src/recorder/pipeline/names.py` | reads finished conversations for names, and suggests them for voices |
| `src/recorder/pipeline/llm.py` | the language model, through Ollama's HTTP API |
| `src/recorder/pipeline/enrollment.py` | `recorder voices enroll`: embeddings of the owner's voice from a recording |
| `src/recorder/pipeline/voice_tuning.py` | `recorder voices tune`: how well people are told apart at each threshold |
| `src/recorder/pipeline/conversations.py` | utterances to conversations, on silences and length |
| `src/recorder/pipeline/stt.py` | faster-whisper and the hallucination filters |
| `src/recorder/audio/windows.py` | groups chunks into windows; maps audio offsets to real time |
| `src/recorder/audio/codecs.py` | in-memory decoders (`pcm_s16le`, `ima_adpcm_256`) |
| `src/recorder/audio/spool.py` | RAM-only spool, one file per chunk |
| `tests/` | unit tests; `test_firmware_adpcm.py` checks the C encoder against the Python decoder bit for bit |
| `tests/db/` | migration, constraint, deletion, search and queue tests against a real PostgreSQL |
