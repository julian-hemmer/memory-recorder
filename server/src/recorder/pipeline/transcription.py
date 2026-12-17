"""From spooled chunks to utterances: plan windows, claim one, transcribe it, find who speaks, delete its audio.

`windows` is the work queue (docs/database.md). Logs and `last_error` never contain what was said.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import numpy as np
from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from ..audio.codecs import CodecError, decode_to_float
from ..audio.spool import Spool
from ..audio.windows import OffsetMap, chunk_end, plan_windows
from ..config import SpeakersCfg, WindowCfg
from ..db.models import Chunk, Recording, Utterance, Window, WindowStatus
from .diarization import Diarizer, Speaker, assign_speakers
from .stt import Audio, Sentence, SpeechToText
from .voices import recognise

log = logging.getLogger(__name__)

PLANNER_LOCK = 20_001  # advisory lock: one worker plans at a time
ORPHAN_AGE_S = 600  # /ingest writes the file just before it commits the row, so a young file may still get one

CLAIM = """
UPDATE windows
SET status = 'processing', attempts = attempts + 1, locked_until = now() + make_interval(secs => :lease)
WHERE id = (
    SELECT id FROM windows
    WHERE status = 'pending' OR (status = 'processing' AND locked_until < now())
    ORDER BY id
    FOR UPDATE SKIP LOCKED
    LIMIT 1
)
RETURNING id, attempts
"""


@dataclass(frozen=True)
class Claim:
    """The attempt number also proves that the window is still ours: another worker's claim increments it."""

    window_id: int
    attempt: int


@dataclass(frozen=True)
class ClaimedChunk:
    chunk: Chunk
    path: Path


def describe(error: Exception) -> str:
    """Database errors quote the row they refused, hence the transcript: keep only their type."""
    if isinstance(error, DBAPIError):
        return type(error.orig).__name__
    return f"{type(error).__name__}: {error}"[:2000]


def to_utterance(window_id: int, sentence: Sentence, times: OffsetMap) -> Utterance:
    starts_at = times.start(sentence.start_s)

    def seconds(moment: float) -> float:
        return round(max(0.0, moment), 2)

    return Utterance(
        window_id=window_id,
        speaker_slot=sentence.slot,
        starts_at=starts_at,
        # The relay's clock can step back between two chunks.
        ends_at=max(starts_at, times.end(sentence.end_s)),
        text=sentence.text,
        words=[
            {
                "word": word.text,
                "start": seconds((times.start(word.start_s) - starts_at).total_seconds()),
                "end": seconds((times.end(word.end_s) - starts_at).total_seconds()),
            }
            for word in sentence.words
        ],
    )


class TranscriptionStage:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        spool: Spool,
        stt: SpeechToText,
        cfg: WindowCfg,
        diarizer: Diarizer | None = None,
        speakers: SpeakersCfg | None = None,
    ) -> None:
        self.sessions = sessions
        self.spool = spool
        self.stt = stt
        self.cfg = cfg
        self.diarizer = diarizer
        self.speakers = speakers or SpeakersCfg()

    def step(self) -> bool:
        """Transcribe one window. False when there is nothing to do."""
        self.stt.load()  # before claiming: a failed download must not use up a window's attempts
        self.plan()
        claim = self.claim()
        if claim is None:
            return False
        self.process(claim)
        return True

    def plan(self) -> None:
        """Queue the complete windows among the spooled chunks, and delete audio that nobody will transcribe.

        Starting from the spool rather than from `chunks` keeps this cheap however long the history is, and ignores
        the chunks whose audio was lost in a restart.
        """
        with self.sessions.begin() as session:
            session.execute(select(func.pg_advisory_xact_lock(PLANNER_LOCK)))
            for (device_id, boot_id), files in self.spool.waiting().items():
                self._plan_recording(session, device_id, boot_id, files)

    def _plan_recording(self, session: Session, device_id: str, boot_id: str, files: dict[int, Path]) -> None:
        chunks = session.scalars(
            select(Chunk)
            .join(Recording)
            .where(Recording.device_id == device_id, Recording.boot_id == boot_id)
            .where(Chunk.seq.between(min(files), max(files)))
            .order_by(Chunk.seq)
        ).all()
        for seq in files.keys() - {chunk.seq for chunk in chunks}:
            self._delete_orphan(files[seq])
        chunks = [chunk for chunk in chunks if chunk.seq in files]
        if not chunks:
            return
        recording_id = chunks[0].recording_id
        windows = session.scalars(
            select(Window).where(Window.recording_id == recording_id, Window.last_seq >= chunks[0].seq)
        ).all()
        status = {seq: window.status for window in windows for seq in range(window.first_seq, window.last_seq + 1)}
        for chunk in chunks:
            if status.get(chunk.seq) in (WindowStatus.DONE, WindowStatus.FAILED):
                # The worker stopped between the commit and the deletion.
                files[chunk.seq].unlink(missing_ok=True)
        waiting = [chunk for chunk in chunks if chunk.seq not in status]
        now = session.execute(select(func.now())).scalar_one()
        for window in plan_windows(waiting, now, self.cfg):
            session.execute(
                insert(Window).values(
                    recording_id=recording_id,
                    first_seq=window[0].seq,
                    last_seq=window[-1].seq,
                    starts_at=window[0].starts_at,
                    ends_at=max(chunk_end(chunk) for chunk in window),
                )
            )

    def _delete_orphan(self, path: Path) -> None:
        """Audio without a row: its recording was deleted."""
        try:
            if time.time() - path.stat().st_mtime > ORPHAN_AGE_S:
                path.unlink()
        except FileNotFoundError:
            pass

    def claim(self) -> Claim | None:
        with self.sessions.begin() as session:
            row = session.execute(text(CLAIM), {"lease": self.cfg.lease_s}).one_or_none()
        return Claim(row.id, row.attempts) if row else None

    def process(self, claim: Claim) -> None:
        chunks = self._chunks(claim)
        if claim.attempt > self.cfg.max_attempts:  # the previous attempts killed the worker
            self._fail(claim, chunks, "the worker stopped during every attempt")
            return
        started = time.monotonic()
        try:
            audio, times = self._read(chunks)
            if not times.n_samples:
                self._fail(claim, chunks, "no audio left in the spool")
                return
            sentences, speakers = self._separate(audio, self.stt.transcribe(audio))
            stored = self._store(claim, sentences, speakers, times)
        except Exception as error:
            reason = describe(error)
            log.error("window %d, attempt %d: %s", claim.window_id, claim.attempt, reason)
            if claim.attempt >= self.cfg.max_attempts:
                self._fail(claim, chunks, reason)
            else:
                self._retry_later(claim, reason)
            return
        if not stored:
            log.warning("window %d was taken over or deleted: result ignored", claim.window_id)
            return
        self._delete(chunks)
        log.info(
            "window %d: %d utterances, %d speakers, from %.0f s of audio in %.1f s",
            claim.window_id,
            len(sentences),
            len({sentence.slot for sentence in sentences} - {None}),
            len(audio) / times.sample_rate,
            time.monotonic() - started,
        )

    def _chunks(self, claim: Claim) -> list[ClaimedChunk]:
        with self.sessions() as session:
            rows = session.execute(
                select(Chunk, Recording.device_id, Recording.boot_id)
                .join(Recording, Recording.id == Chunk.recording_id)
                .join(Window, Window.recording_id == Chunk.recording_id)
                .where(Window.id == claim.window_id, Chunk.seq.between(Window.first_seq, Window.last_seq))
                .order_by(Chunk.seq)
            ).all()
        return [
            ClaimedChunk(chunk, self.spool.path(device_id, boot_id, chunk.seq)) for chunk, device_id, boot_id in rows
        ]

    def _read(self, chunks: Sequence[ClaimedChunk]) -> tuple[Audio, OffsetMap]:
        """The audio end to end. An unreadable chunk is left out: it must not cost the whole window."""
        times = OffsetMap(chunks[0].chunk.sample_rate if chunks else 1)
        pieces: list[Audio] = []
        for item in chunks:
            chunk = item.chunk
            try:
                piece = decode_to_float(chunk.codec, item.path.read_bytes())[: chunk.n_samples]  # without the padding
            except (FileNotFoundError, CodecError) as error:
                log.warning("chunk %d/%d skipped: %s", chunk.recording_id, chunk.seq, type(error).__name__)
                continue
            times.append(chunk.starts_at, len(piece))
            pieces.append(piece)
        return np.concatenate(pieces) if pieces else np.zeros(0, dtype=np.float32), times

    def _separate(self, audio: Audio, sentences: list[Sentence]) -> tuple[list[Sentence], list[Speaker]]:
        """Who says what. The transcript matters more: when this fails it is kept, without speakers."""
        if self.diarizer is None or not sentences:
            return sentences, []
        try:
            diarization = self.diarizer.diarize(audio)
            return assign_speakers(sentences, diarization.turns), diarization.speakers
        except Exception as error:
            log.error("no speakers for this window: %s", describe(error))
            return sentences, []

    def _store(self, claim: Claim, sentences: list[Sentence], speakers: list[Speaker], times: OffsetMap) -> bool:
        """Utterances and status together, so that a retry never finds half a window."""
        with self.sessions.begin() as session:
            done = self._update(
                session,
                claim,
                status=WindowStatus.DONE.value,
                offset_map=times.to_json(),
                processed_at=func.now(),
                locked_until=None,
                last_error=None,
            )
            if done:
                utterances = [to_utterance(claim.window_id, sentence, times) for sentence in sentences]
                session.add_all(utterances)
                session.flush()
                if self.diarizer is not None and speakers:
                    recognise(session, utterances, speakers, self.diarizer.model, self.speakers)
        return done

    def _retry_later(self, claim: Claim, reason: str) -> None:
        """Keep the window leased for a while: it becomes claimable when the lease expires."""
        with self.sessions.begin() as session:
            retry_at = func.now() + timedelta(seconds=self.cfg.retry_delay_s)
            self._update(session, claim, locked_until=retry_at, last_error=reason)

    def _fail(self, claim: Claim, chunks: Sequence[ClaimedChunk], reason: str) -> None:
        """Give up, and delete the audio: it is never kept longer than the attempts."""
        with self.sessions.begin() as session:
            failed = self._update(
                session,
                claim,
                status=WindowStatus.FAILED.value,
                processed_at=func.now(),
                locked_until=None,
                last_error=reason,
            )
        if failed:
            self._delete(chunks)
            log.error("window %d given up: %s", claim.window_id, reason)

    def _update(self, session: Session, claim: Claim, **values: object) -> bool:
        """False when the window is no longer ours."""
        updated = session.execute(
            update(Window)
            .where(
                Window.id == claim.window_id,
                Window.attempts == claim.attempt,
                Window.status == WindowStatus.PROCESSING.value,
            )
            .values(**values)
            .returning(Window.id)
        )
        return updated.scalar_one_or_none() is not None

    def _delete(self, chunks: Sequence[ClaimedChunk]) -> None:
        for item in chunks:
            item.path.unlink(missing_ok=True)
