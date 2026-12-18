# Database

PostgreSQL 17 with the [pgvector](https://github.com/pgvector/pgvector) extension (`pgvector/pgvector:pg17`, the image
used by `compose.yaml`). Access goes through SQLAlchemy 2 and psycopg 3; the schema is versioned with Alembic.
Audio never reaches the database: only transcripts, summaries, events, voice embeddings and device state.

## Schema

```mermaid
erDiagram
    devices ||--o{ recordings : "one per boot"
    recordings ||--o{ chunks : "received audio"
    recordings ||--o{ windows : "transcription units"
    recordings ||--o{ segments : "conversations"
    windows ||--o{ utterances : ""
    segments |o--o{ utterances : ""
    segments ||--o{ events : ""
    segments ||--o{ text_embeddings : ""
    segments ||--o{ name_evidence : ""
    voices |o--o{ utterances : "attributed to"
    voices ||--o{ voice_embeddings : ""
    voices ||--o{ name_evidence : ""
    utterances |o--o{ voice_embeddings : "source"
    utterances |o--o{ name_evidence : "cue"
```

| Table | Holds |
|---|---|
| `devices` | one row per pin (`pin-a1b2c3`): relay, firmware, last telemetry, mute and sleep state |
| `recordings` | one per device boot (`boot_id`), with the timezone used to resolve relative dates |
| `chunks` | one row per chunk accepted by `/ingest` (start time, codec, samples), never the audio; kept after transcription so that retries are recognised |
| `windows` | a few minutes of chunks put together for Whisper; doubles as the work queue |
| `utterances` | transcribed speech with word timestamps, diarisation slot, optional voice and conversation |
| `segments` | conversations: time range, summary, key facts |
| `events` | dated things extracted from a conversation (`when_text` as heard, `when_at` resolved) |
| `voices`, `voice_embeddings` | people the system recognises and their voice vectors, each tagged with its model |
| `name_evidence` | cues such as "Salut Marc" accumulated per voice before a name is suggested |
| `text_embeddings` | one vector per conversation and model, for semantic search |
| `web_sessions` | the open logins of the web UI (id, expiry, fingerprint of the password hash); no link to the other tables |

## Conventions

- **Keys**: `bigint GENERATED ALWAYS AS IDENTITY`. `devices.id` is the protocol's device id, checked against
  `[A-Za-z0-9_-]{1,64}`.
- **Time**: always `timestamptz`; connections run in UTC. The recording's `timezone` is stored next to it.
- **Names**: one naming convention on the metadata (`pk_`, `fk_`, `uq_`, `ck_`, `ix_` prefixes), so constraints get the
  same name everywhere and migrations can drop them. A test enforces it.
- **Enumerations** are `text` with a `CHECK` (`windows.status`, `name_evidence.cue`): changing a native enum needs a
  table-locking migration, changing a check does not.
- **Foreign keys** are indexed (a test checks every one), and deletions are decided in the database, not in Python.

## Deletion

| Delete | What follows |
|---|---|
| a device or a recording | its chunks, windows, conversations, utterances, events, embeddings, name evidence |
| a conversation (or a time range of them) | its utterances, events, text embeddings, name evidence; the windows stay |
| a voice | its embeddings and name evidence; utterances stay with `voice_id` set to null |
| an utterance | embeddings and evidence that pointed at it keep existing, with the link set to null |

## Search

- **Full text**: `utterances.fts` and `segments.summary_fts` are generated columns,
  `to_tsvector('french', …)`, with GIN indexes. The configuration is explicit because a generated column needs an
  immutable expression.
- **Vectors**: columns are plain `vector` (any dimension) and every row records its `model`. Postgres can only index
  a fixed dimension, so the configured model gets a partial HNSW index on a cast:

  ```sql
  CREATE INDEX ix_text_embeddings_bge_m3_hnsw ON text_embeddings
      USING hnsw ((embedding::vector(1024)) vector_cosine_ops) WHERE model = 'bge-m3';
  ```

  A check constraint keeps that model's rows at 1024 dimensions, and queries must repeat the cast and the
  `WHERE model = 'bge-m3'` to use the index. Changing the embedding model means a migration (new check, new index) and
  re-embedding. Voice embeddings stay unindexed: a few hundred vectors are searched exactly.

## Work queue

`windows.status` (`pending`, `processing`, `done`, `failed`) with `attempts` and `locked_until` is the queue; a partial
index covers only the open windows. Workers claim with `FOR UPDATE SKIP LOCKED` and a lease, so two workers never take
the same window and a crashed worker's window becomes claimable again when its lease expires (the claim statement,
`CLAIM` in `pipeline/transcription.py`, is exercised in `tests/db/test_queue.py`). A failed attempt keeps the window
`processing` and shortens its lease to `window.retry_delay_s`; after `window.max_attempts` the window is `failed`.
Results are written only if `attempts` is still the number the worker claimed. Handlers must be idempotent. `NOTIFY` may
wake workers up, but the table stays the source of truth.

A window covers consecutive `seq` only. `offset_map` lists the pieces of audio that were transcribed
(`{"sample": first sample in the window's audio, "starts_at": real time}`), and `utterances.words` holds
`{"word", "start", "end"}` in seconds from the utterance's `starts_at`.

`utterances.speaker_slot` numbers the speakers of one window in the order they first speak: the same slot in two windows
is not the same person. It is null when the speakers could not be told apart.

## Voices

`utterances.voice_id` says who speaks, whatever the window (`pipeline/voices.py`, settings in `speakers:` of
`base.yaml`). pyannote gives one embedding per speaker of a window, which is compared with each voice: the score is the
average cosine similarity with the embeddings of that voice. From `match_threshold` on, the speaker is that voice;
otherwise a new row of `voices` without a name, shown as "Unknown #N" where N is its id. `voice_id` stays null when
someone new says too little (`min_speech_s`).

Each window adds one embedding to the voice, linked to the longest utterance it comes from. Above
`max_embeddings_per_voice`, the oldest are deleted, except for the owner's (`is_owner`) embeddings without an
utterance: those come from `recorder voices enroll`, which replaces them when run again. Merging two voices moves the utterances, embeddings and name
evidence of the second one to the first, then deletes it, and keeps the names refused for either. An advisory lock makes
workers and merges take turns.

`name_evidence` holds one row per cue that a voice is called something (`pipeline/names.py`): who is called "Marc"
(`addressed`), introduced (`introduced`), or says their own name (`self_introduced`), with the conversation and the
utterance where it was said. The worker writes them per conversation, replacing those it wrote before for it. A name
with `speakers.name_min_evidence` rows for a voice is suggested in the web UI, unless the voice already has it or it is
in `voices.rejected_names` (case and accents folded). `voices.name` only changes when the user confirms.

## Conversations

`utterances.segment_id` is null until the worker puts the utterance into a conversation (`pipeline/conversations.py`,
settings in `conversation:` of `base.yaml`). A conversation ends after a silence of `gap_s`; one still shorter than
`min_s` waits `short_gap_s` instead; one that reaches `max_s` continues in a new row. They belong to one recording, so
a reboot of the pin also ends the conversation.

A row can therefore change after it was created: later or late speech extends it, or joins it with the next one (the
earliest row keeps its id, the other is deleted). It is never split. Each change sets `summary` back to null and
`key_facts` to empty, which means "to summarise again"; whoever writes the summary also replaces the events and
embeddings. It also sets `names_checked_at` back to null: "to read for names again".

## Working with migrations

From `server/`, with `DATABASE_URL` set (see `.env.example`; the database must be reachable):

```bash
uv run alembic upgrade head                                  # apply
uv run alembic downgrade -1                                  # undo the last one
uv run alembic revision --autogenerate -m "add voices.note"  # draft from the models, then review it
uv run alembic check                                         # fails when models and migrations disagree
uv run alembic upgrade head --sql                            # print the SQL without connecting
```

In the container: `docker compose run --rm server alembic -c /app/server/alembic.ini upgrade head`.

Review every autogenerated migration: renames appear as a drop plus an add, and expression indexes and generated
columns are not always detected. Write a working `downgrade()`.

## Tests

`uv run pytest tests/db` needs Docker (testcontainers starts `pgvector/pgvector:pg17`) or a reachable PostgreSQL in
`TEST_DATABASE_URL`, whose user can create databases (CI uses a service container). One migrated template database is
built per run and every test gets a copy of it. The suite covers:

- migrations with pytest-alembic: single head, upgrade, model and DDL in sync, up/down consistency, and the command
  line path (`upgrade`, `check`, `downgrade`, offline SQL)
- structure: primary keys, indexed foreign keys, constraint names
- every constraint, with rows that must be rejected
- deletion behaviour of every foreign key
- French full-text matching, HNSW and GIN index usage, the queue claim under concurrency
