"""From utterances to conversations (`segments`): speech belongs together until a silence is long enough.

Conversations grow as windows are transcribed, in whatever order that happens: new speech extends a conversation, opens
one, or fills the silence between two, which then become one. An existing conversation is never split.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session, sessionmaker

from ..config import ConversationCfg
from ..db.models import Recording, Segment, Utterance, Window

log = logging.getLogger(__name__)

CONVERSATIONS_LOCK = 21_001  # advisory lock: one worker groups at a time


@dataclass(frozen=True)
class Block:
    """Speech that stays together: a new utterance, or a conversation that already exists."""

    starts_at: datetime
    ends_at: datetime
    utterance_id: int | None = None
    segment_id: int | None = None


@dataclass
class Conversation:
    blocks: list[Block]
    starts_at: datetime
    ends_at: datetime

    def accepts(self, block: Block, cfg: ConversationCfg) -> bool:
        if block.starts_at <= self.ends_at:  # overlapping conversations would make no sense, whatever their length
            return True
        short = self.ends_at - self.starts_at < timedelta(seconds=cfg.min_s)
        silence = block.starts_at - self.ends_at
        length = block.ends_at - self.starts_at
        return silence <= longest_silence(cfg, short) and length <= timedelta(seconds=cfg.max_s)

    def add(self, block: Block) -> None:
        self.blocks.append(block)
        self.ends_at = max(self.ends_at, block.ends_at)


def longest_silence(cfg: ConversationCfg, short: bool) -> timedelta:
    return timedelta(seconds=max(cfg.gap_s, cfg.short_gap_s) if short else cfg.gap_s)


def group(blocks: Iterable[Block], cfg: ConversationCfg) -> list[Conversation]:
    """Only looks back, so that the result does not depend on where the transcription windows were cut."""
    conversations: list[Conversation] = []
    for block in sorted(blocks, key=lambda block: (block.starts_at, block.ends_at)):
        if conversations and conversations[-1].accepts(block, cfg):
            conversations[-1].add(block)
        else:
            conversations.append(Conversation([block], block.starts_at, block.ends_at))
    return conversations


class ConversationStage:
    def __init__(self, sessions: sessionmaker[Session], cfg: ConversationCfg) -> None:
        self.sessions = sessions
        self.cfg = cfg

    def step(self) -> bool:
        """Put the new utterances of one window into conversations. False when there is nothing to do."""
        with self.sessions.begin() as session:
            session.execute(select(func.pg_advisory_xact_lock(CONVERSATIONS_LOCK)))
            window = session.execute(
                select(Window.id, Window.recording_id)
                .join(Utterance)
                .join(Recording, Recording.id == Window.recording_id)
                .where(Utterance.segment_id.is_(None))
                .order_by(Utterance.id)
                .limit(1)
                .with_for_update(key_share=True, read=True, of=Recording)  # not deleted before we commit
            ).one_or_none()
            if window is None:
                return False
            new = [
                Block(row.starts_at, row.ends_at, utterance_id=row.id)
                for row in session.execute(
                    select(Utterance.id, Utterance.starts_at, Utterance.ends_at).where(
                        Utterance.window_id == window.id, Utterance.segment_id.is_(None)
                    )
                )
            ]
            for conversation in group(new + self._neighbours(session, window.recording_id, new), self.cfg):
                self._store(session, window.recording_id, conversation)
        log.info("window %d: %d utterances put into conversations", window.id, len(new))
        return True

    def _neighbours(self, session: Session, recording_id: int, new: list[Block]) -> list[Block]:
        """The conversations close enough to be affected, locked so that the user cannot delete one meanwhile."""
        reach = longest_silence(self.cfg, short=True)
        rows = session.execute(
            select(Segment.id, Segment.starts_at, Segment.ends_at)
            .where(
                Segment.recording_id == recording_id,
                Segment.starts_at <= max(block.ends_at for block in new) + reach,
                Segment.ends_at >= min(block.starts_at for block in new) - reach,
            )
            .order_by(Segment.id)
            .with_for_update()
        )
        return [Block(row.starts_at, row.ends_at, segment_id=row.id) for row in rows]

    def _store(self, session: Session, recording_id: int, conversation: Conversation) -> None:
        existing = [block.segment_id for block in conversation.blocks if block.segment_id is not None]
        added = [block.utterance_id for block in conversation.blocks if block.utterance_id is not None]
        if not added and len(existing) == 1:
            return
        if existing:
            kept, *merged = existing
            session.execute(
                update(Segment)
                .where(Segment.id == kept)
                # The summary no longer covers everything that was said: NULL means "to summarise", and "to read for
                # names".
                .values(
                    starts_at=conversation.starts_at,
                    ends_at=conversation.ends_at,
                    summary=None,
                    key_facts=[],
                    names_checked_at=None,
                )
            )
        else:
            segment = Segment(recording_id=recording_id, starts_at=conversation.starts_at, ends_at=conversation.ends_at)
            session.add(segment)
            session.flush()
            kept, merged = segment.id, []
        session.execute(update(Utterance).where(Utterance.id.in_(added)).values(segment_id=kept))
        if merged:  # move the utterances first: deleting a conversation deletes what it contains
            session.execute(update(Utterance).where(Utterance.segment_id.in_(merged)).values(segment_id=kept))
            session.execute(delete(Segment).where(Segment.id.in_(merged)))
