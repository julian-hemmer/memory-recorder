from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from docker.errors import DockerException
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.orm import Session
from testcontainers.community.postgres import PostgresContainer

from recorder.db import create_db_engine

SERVER_DIR = Path(__file__).resolve().parents[2]
ALEMBIC_INI = SERVER_DIR / "alembic.ini"
POSTGRES_IMAGE = "pgvector/pgvector:pg17"


def unique_name(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex}"


def create_database(admin: Engine, name: str, template: str | None = None) -> None:
    suffix = f' TEMPLATE "{template}"' if template else ""
    with admin.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"{suffix}'))


def drop_database(admin: Engine, name: str) -> None:
    with admin.connect() as connection:
        connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


def upgrade(url: URL, revision: str = "head") -> None:
    engine = create_engine(url)
    config = Config(str(ALEMBIC_INI))
    try:
        with engine.connect() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, revision)
            connection.commit()
    finally:
        engine.dispose()


@pytest.fixture(scope="session")
def admin_url() -> Iterator[URL]:
    configured = os.environ.get("TEST_DATABASE_URL")
    if configured:
        yield make_url(configured)
        return
    try:
        container = PostgresContainer(POSTGRES_IMAGE, driver="psycopg")
        container.start()
    except DockerException as error:
        pytest.skip(f"no PostgreSQL available, set TEST_DATABASE_URL or start Docker ({error})")
    try:
        yield make_url(container.get_connection_url())
    finally:
        container.stop()


@pytest.fixture(scope="session")
def admin_engine(admin_url: URL) -> Iterator[Engine]:
    engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    yield engine
    engine.dispose()


@pytest.fixture(scope="session")
def template_database(admin_url: URL, admin_engine: Engine) -> Iterator[str]:
    name = unique_name("template")
    create_database(admin_engine, name)
    try:
        upgrade(admin_url.set(database=name))
        yield name
    finally:
        drop_database(admin_engine, name)


@pytest.fixture
def blank_database_url(admin_url: URL, admin_engine: Engine) -> Iterator[URL]:
    name = unique_name("blank")
    create_database(admin_engine, name)
    try:
        yield admin_url.set(database=name)
    finally:
        drop_database(admin_engine, name)


@pytest.fixture
def database_url(admin_url: URL, admin_engine: Engine, template_database: str) -> Iterator[URL]:
    name = unique_name("test")
    create_database(admin_engine, name, template=template_database)
    try:
        yield admin_url.set(database=name)
    finally:
        drop_database(admin_engine, name)


@pytest.fixture
def engine(database_url: URL) -> Iterator[Engine]:
    engine = create_db_engine(database_url.render_as_string(hide_password=False))
    yield engine
    engine.dispose()


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with Session(engine) as session:
        yield session


@pytest.fixture
def alembic_config() -> dict[str, Any]:
    return {"file": str(ALEMBIC_INI)}


@pytest.fixture
def alembic_engine(blank_database_url: URL) -> Iterator[Engine]:
    engine = create_engine(blank_database_url)
    yield engine
    engine.dispose()
