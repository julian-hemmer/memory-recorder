from __future__ import annotations

from collections import defaultdict
from typing import Any

from pytest_alembic import MigrationContext, tests
from sqlalchemy import Engine, text

from recorder.db.models import Base


def test_single_head_revision(alembic_runner: MigrationContext) -> None:
    tests.test_single_head_revision(alembic_runner)


def test_upgrade(alembic_runner: MigrationContext) -> None:
    tests.test_upgrade(alembic_runner)


def test_model_definitions_match_ddl(alembic_runner: MigrationContext) -> None:
    tests.test_model_definitions_match_ddl(alembic_runner)


def test_up_down_consistency(alembic_runner: MigrationContext) -> None:
    tests.test_up_down_consistency(alembic_runner)


def test_downgrade_to_base_leaves_only_the_version_table(
    alembic_runner: MigrationContext, alembic_engine: Engine
) -> None:
    alembic_runner.migrate_up_to("heads")
    alembic_runner.migrate_down_to("base")
    with alembic_engine.connect() as connection:
        tables = (
            connection.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename"))
            .scalars()
            .all()
        )
    assert tables == ["alembic_version"]


def test_vector_extension_is_installed(engine: Engine) -> None:
    with engine.connect() as connection:
        version = connection.execute(text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")).scalar()
    assert version is not None


def test_every_model_table_exists(engine: Engine) -> None:
    with engine.connect() as connection:
        tables = set(
            connection.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")).scalars().all()
        )
    assert set(Base.metadata.tables) <= tables


FOREIGN_KEYS = """
SELECT c.conrelid::regclass::text AS table_name,
       c.conname AS constraint_name,
       array_agg(a.attname ORDER BY k.ord) AS columns
FROM pg_constraint c
CROSS JOIN LATERAL unnest(c.conkey) WITH ORDINALITY AS k(attnum, ord)
JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.attnum
WHERE c.contype = 'f' AND c.connamespace = 'public'::regnamespace
GROUP BY c.oid, c.conrelid, c.conname
"""

INDEXES = """
SELECT i.indrelid::regclass::text AS table_name,
       array_agg(a.attname ORDER BY k.ord) AS columns
FROM pg_index i
CROSS JOIN LATERAL unnest(i.indkey::int2[]) WITH ORDINALITY AS k(attnum, ord)
JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum
JOIN pg_class t ON t.oid = i.indrelid
WHERE t.relnamespace = 'public'::regnamespace AND k.attnum > 0
GROUP BY i.indexrelid, i.indrelid
"""


def test_every_foreign_key_is_backed_by_an_index(engine: Engine) -> None:
    with engine.connect() as connection:
        foreign_keys: list[Any] = list(connection.execute(text(FOREIGN_KEYS)))
        indexed: dict[str, list[list[str]]] = defaultdict(list)
        for table_name, columns in connection.execute(text(INDEXES)):
            indexed[table_name].append(list(columns))
    unindexed = [
        f"{table_name}.{constraint_name}"
        for table_name, constraint_name, columns in foreign_keys
        if not any(index[: len(columns)] == list(columns) for index in indexed[table_name])
    ]
    assert unindexed == []


def test_every_table_has_a_primary_key(engine: Engine) -> None:
    with engine.connect() as connection:
        without_key = (
            connection.execute(
                text(
                    "SELECT t.tablename FROM pg_tables t WHERE t.schemaname = 'public' AND NOT EXISTS ("
                    "SELECT 1 FROM pg_constraint c WHERE c.conrelid = format('public.%I', t.tablename)::regclass "
                    "AND c.contype = 'p')"
                )
            )
            .scalars()
            .all()
        )
    assert without_key == []


def test_constraint_names_follow_the_convention(engine: Engine) -> None:
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT conname, contype FROM pg_constraint WHERE connamespace = 'public'::regnamespace "
                "AND contype IN ('p', 'u', 'f', 'c') AND conrelid::regclass::text <> 'alembic_version'"
            )
        ).all()
    prefixes = {"p": "pk_", "u": "uq_", "f": "fk_", "c": "ck_"}
    misnamed = [name for name, kind in rows if not name.startswith(prefixes[kind])]
    assert misnamed == []
