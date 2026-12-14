from __future__ import annotations

import os
import subprocess
import sys

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL

from .conftest import SERVER_DIR


def alembic(url: URL, *arguments: str) -> subprocess.CompletedProcess[str]:
    environment = {**os.environ, "DATABASE_URL": url.render_as_string(hide_password=False)}
    return subprocess.run(
        [sys.executable, "-m", "alembic", *arguments],
        cwd=SERVER_DIR,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )


def table_names(url: URL) -> set[str]:
    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            return set(
                connection.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")).scalars().all()
            )
    finally:
        engine.dispose()


def test_command_line_upgrade_reads_the_database_url_from_the_environment(blank_database_url: URL) -> None:
    result = alembic(blank_database_url, "upgrade", "head")
    assert result.returncode == 0, result.stderr
    assert {"devices", "utterances", "alembic_version"} <= table_names(blank_database_url)


def test_command_line_check_reports_no_drift_after_upgrade(blank_database_url: URL) -> None:
    assert alembic(blank_database_url, "upgrade", "head").returncode == 0
    result = alembic(blank_database_url, "check")
    assert result.returncode == 0, result.stderr


def test_command_line_downgrade_removes_every_table(blank_database_url: URL) -> None:
    assert alembic(blank_database_url, "upgrade", "head").returncode == 0
    result = alembic(blank_database_url, "downgrade", "base")
    assert result.returncode == 0, result.stderr
    assert table_names(blank_database_url) == {"alembic_version"}


def test_command_line_current_reports_the_head_revision(blank_database_url: URL) -> None:
    assert alembic(blank_database_url, "upgrade", "head").returncode == 0
    result = alembic(blank_database_url, "current")
    assert "0001" in result.stderr + result.stdout


def test_offline_mode_renders_sql_without_a_database(blank_database_url: URL) -> None:
    result = alembic(blank_database_url, "upgrade", "head", "--sql")
    assert result.returncode == 0, result.stderr
    assert "CREATE TABLE devices" in result.stdout
    assert "CREATE EXTENSION IF NOT EXISTS vector" in result.stdout
