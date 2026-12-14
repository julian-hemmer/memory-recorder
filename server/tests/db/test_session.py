from __future__ import annotations

from sqlalchemy import Engine, text
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session

from recorder.db import create_db_engine, create_session_factory

from .factories import make_device


def test_connections_use_utc(engine: Engine) -> None:
    with engine.connect() as connection:
        assert connection.execute(text("SHOW timezone")).scalar() == "UTC"


def test_engine_checks_connections_before_use(engine: Engine) -> None:
    assert engine.pool._pre_ping is True


def test_engine_accepts_an_explicit_url(database_url: URL) -> None:
    engine = create_db_engine(database_url.render_as_string(hide_password=False))
    try:
        with engine.connect() as connection:
            assert connection.execute(text("SELECT 1")).scalar() == 1
    finally:
        engine.dispose()


def test_session_factory_keeps_objects_usable_after_commit(engine: Engine) -> None:
    factory = create_session_factory(engine)
    with factory() as session:
        device = make_device(session)
        session.commit()
        assert device.id == "pin-a1b2c3"


def test_session_factory_builds_independent_sessions(engine: Engine) -> None:
    factory = create_session_factory(engine)
    with factory() as writer, factory() as reader:
        make_device(writer)
        assert reader.execute(text("SELECT count(*) FROM devices")).scalar() == 0
        writer.commit()
        assert reader.execute(text("SELECT count(*) FROM devices")).scalar() == 1


def test_rolled_back_work_leaves_no_trace(session: Session) -> None:
    make_device(session)
    session.rollback()
    assert session.execute(text("SELECT count(*) FROM devices")).scalar() == 0
