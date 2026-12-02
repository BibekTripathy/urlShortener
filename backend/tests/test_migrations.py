"""Alembic migrations and init_db stamping logic (temporary SQLite files)."""

import asyncio
import sqlite3

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect

from app import init_db
from app.init_db import BASELINE, alembic_config, migrate
from app.models import Base


def _urls(tmp_path, name="m.db"):
    path = tmp_path / name
    return path, f"sqlite+aiosqlite:///{path}", f"sqlite:///{path}"


def _tables(sync_url) -> set[str]:
    eng = create_engine(sync_url)
    try:
        return set(inspect(eng).get_table_names())
    finally:
        eng.dispose()


def _version(path) -> str | None:
    with sqlite3.connect(path) as conn:
        row = conn.execute("SELECT version_num FROM alembic_version").fetchone()
    return row[0] if row else None


def _head() -> str:
    return ScriptDirectory.from_config(alembic_config("sqlite://")).get_current_head()


def test_upgrade_matches_models_and_downgrades(tmp_path):
    _, url, sync_url = _urls(tmp_path)
    cfg = alembic_config(url)
    command.upgrade(cfg, "head")

    eng = create_engine(sync_url)
    try:
        with eng.connect() as conn:
            diffs = compare_metadata(MigrationContext.configure(conn), Base.metadata)
        assert diffs == []
        idx = {i["name"]: i for i in inspect(eng).get_indexes("links")}
        assert idx["ix_links_code"]["unique"]
    finally:
        eng.dispose()

    command.downgrade(cfg, "base")
    assert _tables(sync_url) == {"alembic_version"}


async def test_init_db_fresh_and_idempotent(tmp_path):
    path, url, sync_url = _urls(tmp_path)
    assert await migrate(url) == "upgraded"
    assert {"links", "alembic_version"} <= _tables(sync_url)
    assert _version(path) == _head()

    with sqlite3.connect(path) as conn:
        conn.execute(
            "INSERT INTO links (code, url, clicks, created_at) "
            "VALUES ('abc', 'https://x', 0, '2026-01-01')"
        )
    assert await migrate(url) == "upgraded"  # second run: no-op, data kept
    assert _version(path) == _head()
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT count(*) FROM links").fetchone()[0] == 1


async def test_init_db_stamps_v01_db(tmp_path):
    # A true v0.1 DB: schema from revision 0001, but no alembic_version table.
    path, url, sync_url = _urls(tmp_path)
    # env.py uses asyncio.run(), so run alembic in a thread from inside this async test.
    await asyncio.to_thread(command.upgrade, alembic_config(url), BASELINE)
    with sqlite3.connect(path) as conn:
        conn.execute("DROP TABLE alembic_version")
        conn.execute(
            "INSERT INTO links (code, url, clicks, created_at) "
            "VALUES ('old', 'https://old', 5, '2025-01-01')"
        )
    assert _tables(sync_url) == {"links"}

    assert await migrate(url) == f"stamped {BASELINE}, upgraded"
    assert _version(path) == _head()
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT clicks FROM links WHERE code='old'").fetchone() == (5,)


async def test_init_db_stamps_head_when_users_table_exists(tmp_path):
    # A dev DB built by create_all once users exist: everything present, just stamp head.
    path, url, _ = _urls(tmp_path)
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY)")
        conn.execute("CREATE TABLE links (id INTEGER PRIMARY KEY, code TEXT)")
    assert await migrate(url) == "stamped head"
    assert _version(path) == _head()


async def test_init_db_gives_up_when_unreachable(tmp_path, monkeypatch):
    async def boom(db):
        raise OSError("connection refused")

    monkeypatch.setattr(init_db, "table_names", boom)
    with pytest.raises(SystemExit):
        await init_db.wait_for_db(init_db.Database(f"sqlite+aiosqlite:///{tmp_path}/x.db"),
                                  attempts=2, delay=0)
