from __future__ import annotations

from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from .factories import make_device, make_recording, make_window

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
RETURNING id
"""


def seed_windows(session: Session, count: int) -> list[int]:
    recording = make_recording(session, make_device(session))
    ids = [make_window(session, recording, first_seq=index * 20).id for index in range(count)]
    session.commit()
    return ids


def test_concurrent_workers_claim_different_windows(engine: Engine, session: Session) -> None:
    ids = seed_windows(session, 3)
    with engine.connect() as first, engine.connect() as second:
        claimed_first = first.execute(text(CLAIM), {"lease": 600}).scalar()
        claimed_second = second.execute(text(CLAIM), {"lease": 600}).scalar()
        assert claimed_first == ids[0]
        assert claimed_second == ids[1]
        first.commit()
        second.commit()
    with engine.begin() as third:
        assert third.execute(text(CLAIM), {"lease": 600}).scalar() == ids[2]
        assert third.execute(text(CLAIM), {"lease": 600}).scalar() is None


def test_claim_records_attempt_and_lease(engine: Engine, session: Session) -> None:
    ids = seed_windows(session, 1)
    with engine.begin() as connection:
        connection.execute(text(CLAIM), {"lease": 600})
    row = session.execute(
        text("SELECT status, attempts, locked_until > now() FROM windows WHERE id = :id"), {"id": ids[0]}
    ).one()
    assert tuple(row) == ("processing", 1, True)


def test_expired_lease_makes_a_window_claimable_again(engine: Engine, session: Session) -> None:
    ids = seed_windows(session, 2)
    session.execute(
        text("UPDATE windows SET status = 'processing', locked_until = now() - interval '1 minute' WHERE id = :id"),
        {"id": ids[0]},
    )
    session.execute(
        text("UPDATE windows SET status = 'processing', locked_until = now() + interval '1 hour' WHERE id = :id"),
        {"id": ids[1]},
    )
    session.commit()
    with engine.begin() as connection:
        assert connection.execute(text(CLAIM), {"lease": 600}).scalar() == ids[0]
        assert connection.execute(text(CLAIM), {"lease": 600}).scalar() is None


def test_finished_windows_are_never_claimed(engine: Engine, session: Session) -> None:
    recording = make_recording(session, make_device(session))
    make_window(session, recording, first_seq=0, status="done")
    make_window(session, recording, first_seq=20, status="failed")
    session.commit()
    with engine.begin() as connection:
        assert connection.execute(text(CLAIM), {"lease": 600}).scalar() is None


def test_partial_index_covers_only_open_windows(session: Session) -> None:
    recording = make_recording(session, make_device(session))
    make_window(session, recording, first_seq=0, status="pending")
    make_window(session, recording, first_seq=20, status="done")
    session.commit()
    session.execute(text("SET LOCAL enable_seqscan = off"))
    rows = (
        session.execute(
            text(
                "EXPLAIN SELECT id FROM windows "
                "WHERE status = 'pending' OR (status = 'processing' AND locked_until < now())"
            )
        )
        .scalars()
        .all()
    )
    assert "ix_windows_claimable" in "\n".join(rows)
    size = session.execute(
        text("SELECT pg_relation_size('ix_windows_claimable') < pg_relation_size('pk_windows') * 4")
    ).scalar()
    assert size is True
