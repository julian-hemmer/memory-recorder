"""Stage A: the only stage that sees audio. Window -> (1b: diarization) -> Whisper -> utterances -> segments.
The window's audio is deleted from the spool as soon as it is transcribed (or after max_attempts failures)."""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime

import numpy as np

from recorder.audio import codecs
from recorder.audio.spool import Spool
from recorder.audio.windows import OffsetMap, WindowPlan, plan_windows
from recorder.config import Settings
from recorder.db import session_scope
from recorder.eval.labels import carry_over_and_replace
from recorder.models import Recording, Segment, Utterance, Window
from recorder.pipeline.segmenter import group_sentences
from recorder.pipeline.stt import Sentence, Transcriber, stt_params

log = logging.getLogger(__name__)


def _dt(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, UTC)


def diarize(audio: np.ndarray, sentences: list[Sentence], settings: Settings) -> dict:
    """Phase 1b hook: assign speakers to sentences. No-op until then."""
    return {}


class StageA:
    def __init__(self, settings: Settings, spool: Spool, transcriber: Transcriber):
        self.settings = settings
        self.spool = spool
        self.transcriber = transcriber
        self.attempts: dict[tuple[str, str, int], int] = {}

    def ready_windows(self, now_ms: int | None = None) -> list[WindowPlan]:
        now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
        w = self.settings.window
        plans: list[WindowPlan] = []
        for metas in self.spool.streams().values():
            plans.extend(plan_windows(metas, now_ms, w.length_s, w.max_gap_s, w.idle_flush_s))
        plans.sort(key=lambda p: p.start_ms)
        return plans

    def process(self, plan: WindowPlan) -> int | None:
        first = plan.chunks[0]
        key = (first.device_id, first.boot_id, first.seq)
        attempt = self.attempts.get(key, 0) + 1
        self.attempts[key] = attempt
        audio_chunks = [c for c in plan.chunks if c.n_samples > 0]

        with session_scope() as db:
            if db.get(Recording, plan.recording_id) is None:
                log.warning("recording %s no longer exists; dropping its audio", plan.recording_id)
                self.spool.delete(plan.chunks)
                self.attempts.pop(key, None)
                return None
            window = Window(
                recording_id=plan.recording_id,
                first_seq=first.seq,
                last_seq=plan.chunks[-1].seq,
                start_at=_dt(plan.start_ms),
                end_at=_dt(plan.end_ms),
                audio_s=plan.audio_s,
                status="processing",
                attempt=attempt,
                stt_model=self.settings.stt.model,
                stt_params=stt_params(self.settings.stt),
            )
            db.add(window)
            db.flush()
            window_id = window.id

        timings: dict = {"reason": plan.reason}
        try:
            n_segments = 0
            if audio_chunks:
                t0 = time.monotonic()
                audio = np.concatenate([codecs.decode_to_float(c.codec, self.spool.read(c)) for c in audio_chunks])
                omap = OffsetMap.from_chunks(audio_chunks)
                timings["decode_s"] = round(time.monotonic() - t0, 2)
                t0 = time.monotonic()
                sentences, stt_stats = self.transcriber.transcribe(audio)
                timings["stt_s"] = round(time.monotonic() - t0, 2)
                timings["stt"] = stt_stats
                timings["rtf"] = round(timings["stt_s"] / max(plan.audio_s, 0.001), 3)
                diarize(audio, sentences, self.settings)
                del audio
                n_segments = self._store(window_id, plan, sentences, omap)
                speech_s = stt_stats.get("speech_s")
            else:
                speech_s = 0.0
            with session_scope() as db:
                window = db.get(Window, window_id)
                window.status = "done"
                window.speech_s = speech_s
                window.timings = timings
                if plan.is_final:
                    carry_over_and_replace(db, plan.recording_id)
            self.spool.delete(plan.chunks)
            self.attempts.pop(key, None)
            log.info("window %s done: %.0fs audio, %d segments, %s", window_id, plan.audio_s, n_segments, timings)
            return window_id
        except Exception as exc:  # noqa: BLE001 - any failure must not kill the worker
            log.exception("window %s failed (attempt %d)", window_id, attempt)
            with session_scope() as db:
                window = db.get(Window, window_id)
                if window is not None:
                    window.status = "failed"
                    window.error = f"{type(exc).__name__}: {exc}"[:2000]
                    window.timings = timings
            if attempt >= self.settings.window.max_attempts:
                log.error("dropping audio of window %s after %d attempts", window_id, attempt)
                self.spool.delete(plan.chunks)
                self.attempts.pop(key, None)
            return None

    def _store(self, window_id: int, plan: WindowPlan, sentences: list[Sentence], omap: OffsetMap) -> int:
        groups = group_sentences(sentences, self.settings.segmenter)
        with session_scope() as db:
            for group in groups:
                members = [sentences[i] for i in group]
                text = " ".join(s.text for s in members).strip()
                segment = Segment(
                    recording_id=plan.recording_id,
                    window_id=window_id,
                    start_at=_dt(omap.wallclock_ms(members[0].start_s)),
                    end_at=_dt(omap.wallclock_ms(members[-1].end_s)),
                    text=text,
                    word_count=len(text.split()),
                )
                db.add(segment)
                db.flush()
                for s in members:
                    db.add(
                        Utterance(
                            segment_id=segment.id,
                            window_id=window_id,
                            start_at=_dt(omap.wallclock_ms(s.start_s)),
                            end_at=_dt(omap.wallclock_ms(s.end_s)),
                            text=s.text,
                            avg_logprob=s.avg_logprob,
                            no_speech_prob=s.no_speech_prob,
                            words=s.words,
                        )
                    )
        return len(groups)
