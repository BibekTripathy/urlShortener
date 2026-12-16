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
        insp = inspect(eng)
        idx = {i["name"]: i for i in insp.get_indexes("links")}
        assert not idx["ix_links_code"]["unique"]  # unique per domain since 0005
        assert {u["name"]: u["column_names"] for u in insp.get_unique_constraints("links")} \
            == {"uq_links_domain_id_code": ["domain_id", "code"]}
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
            "INSERT INTO links (code, url, clicks, created_at, domain_id) "
            "SELECT 'abc', 'https://x', 0, '2026-01-01', id FROM domains WHERE owner_id IS NULL"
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


async def test_init_db_stamps_head_for_current_dev_db(tmp_path):
    # A dev DB built by create_all with the current models: everything present, stamp head.
    path, url, _ = _urls(tmp_path)
    with sqlite3.connect(path) as conn:
        # `users.session_gen` is the newest sentinel (see init_db.migrate).
        conn.execute(
            "CREATE TABLE users (id INTEGER PRIMARY KEY, email_verified_at TEXT, "
            "sessions_valid_after TEXT, session_gen INTEGER NOT NULL DEFAULT 0)"
        )
        conn.execute(
            "CREATE TABLE links (id INTEGER PRIMARY KEY, code TEXT, deleted_at TEXT, uses INT)"
        )
        conn.execute("CREATE TABLE clicks (id INTEGER PRIMARY KEY)")
        conn.execute("CREATE TABLE domains (id INTEGER PRIMARY KEY)")
        conn.execute("CREATE TABLE threat_urls (id INTEGER PRIMARY KEY)")
    assert await migrate(url) == "stamped head"
    assert _version(path) == _head()


async def test_init_db_pre_m7_db_with_create_all_threat_urls_gets_the_columns(tmp_path):
    # Review finding: a pre-M7 dev DB started once with the M7 app (create_all adds the
    # threat_urls TABLE but never new links COLUMNS) must not be stamped head; 0006 then
    # adds the columns and skips the table that already exists.
    path, url, sync_url = _urls(tmp_path)
    await asyncio.to_thread(command.upgrade, alembic_config(url), "0005")
    with sqlite3.connect(path) as conn:
        conn.execute("DROP TABLE alembic_version")
        conn.execute(
            "CREATE TABLE threat_urls (id INTEGER PRIMARY KEY, url_hash VARCHAR(64) NOT NULL,"
            " source VARCHAR(32) NOT NULL, threat VARCHAR(64) NOT NULL,"
            " fetched_at DATETIME NOT NULL)"
        )
    assert await migrate(url) == "stamped 0005, upgraded"
    assert _version(path) == _head()
    assert {"password_hash", "max_clicks", "uses", "flagged_at", "flag_reason"} <= _columns(
        sync_url, "links"
    )


async def test_init_db_stamps_0005_for_pre_m7_dev_db(tmp_path):
    # A create_all dev DB from M5/M6 (domains, no threat_urls): stamp 0005, then 0006.
    path, url, sync_url = _urls(tmp_path)
    await asyncio.to_thread(command.upgrade, alembic_config(url), "0005")
    with sqlite3.connect(path) as conn:
        conn.execute("DROP TABLE alembic_version")
    assert await migrate(url) == "stamped 0005, upgraded"
    assert _version(path) == _head()
    assert "threat_urls" in _tables(sync_url)
    assert {"password_hash", "max_clicks", "uses"} <= _columns(sync_url, "links")


async def test_init_db_stamps_0003_for_pre_m4_dev_db(tmp_path):
    # A create_all dev DB from M2/M3 (clicks, no links.deleted_at): stamp 0003, then 0004.
    path, url, sync_url = _urls(tmp_path)
    await asyncio.to_thread(command.upgrade, alembic_config(url), "0003")
    with sqlite3.connect(path) as conn:
        conn.execute("DROP TABLE alembic_version")
    assert await migrate(url) == "stamped 0003, upgraded"
    assert _version(path) == _head()
    assert "deleted_at" in _columns(sync_url, "links")


async def test_init_db_stamps_0002_for_pre_analytics_dev_db(tmp_path):
    # A create_all dev DB from M1 (users, no clicks): stamp 0002, then 0003 adds clicks.
    path, url, sync_url = _urls(tmp_path)
    await asyncio.to_thread(command.upgrade, alembic_config(url), "0002")
    with sqlite3.connect(path) as conn:
        conn.execute("DROP TABLE alembic_version")
    assert await migrate(url) == "stamped 0002, upgraded"
    assert _version(path) == _head()
    assert "clicks" in _tables(sync_url)


async def test_init_db_gives_up_when_unreachable(tmp_path, monkeypatch):
    async def boom(db):
        raise OSError("connection refused")

    monkeypatch.setattr(init_db, "table_names", boom)
    with pytest.raises(SystemExit):
        await init_db.wait_for_db(init_db.Database(f"sqlite+aiosqlite:///{tmp_path}/x.db"),
                                  attempts=2, delay=0)


def _columns(sync_url, table) -> set[str]:
    eng = create_engine(sync_url)
    try:
        return {c["name"] for c in inspect(eng).get_columns(table)}
    finally:
        eng.dispose()


def test_upgrade_0002_and_downgrade_to_0001_keeps_links(tmp_path):
    path, url, sync_url = _urls(tmp_path)
    cfg = alembic_config(url)
    command.upgrade(cfg, "0001")
    with sqlite3.connect(path) as conn:
        conn.execute(
            "INSERT INTO links (code, url, clicks, created_at) "
            "VALUES ('old', 'https://old', 5, '2025-01-01')"
        )

    command.upgrade(cfg, "0002")
    assert _version(path) == "0002"
    assert "users" in _tables(sync_url)
    assert "owner_id" in _columns(sync_url, "links")
    eng = create_engine(sync_url)
    try:
        insp = inspect(eng)
        fks = insp.get_foreign_keys("links")
        assert [(fk["constrained_columns"], fk["referred_table"]) for fk in fks] == [
            (["owner_id"], "users")
        ]
        idx = {i["name"]: i for i in insp.get_indexes("links")}
        assert "ix_links_owner_id" in idx and idx["ix_links_code"]["unique"]
        assert {i["name"]: i for i in insp.get_indexes("users")}["ix_users_email"]["unique"]
    finally:
        eng.dispose()
    with sqlite3.connect(path) as conn:  # v0.1 link survived the table rebuild, owner-less
        assert conn.execute("SELECT clicks, owner_id FROM links WHERE code='old'").fetchone() \
            == (5, None)

    command.downgrade(cfg, "0001")
    assert _version(path) == "0001"
    assert _tables(sync_url) == {"links", "alembic_version"}
    assert "owner_id" not in _columns(sync_url, "links")
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT clicks FROM links WHERE code='old'").fetchone() == (5,)


def test_upgrade_0003_and_downgrade_to_0002(tmp_path):
    path, url, sync_url = _urls(tmp_path)
    cfg = alembic_config(url)
    command.upgrade(cfg, "0002")
    with sqlite3.connect(path) as conn:
        conn.execute(
            "INSERT INTO links (code, url, clicks, created_at) "
            "VALUES ('old', 'https://old', 5, '2025-01-01')"
        )

    command.upgrade(cfg, "0003")
    assert _version(path) == "0003"
    assert _columns(sync_url, "clicks") == {
        "id", "link_id", "ts", "referrer_host", "device", "browser", "os", "source"
    }
    eng = create_engine(sync_url)
    try:
        insp = inspect(eng)
        assert [(fk["constrained_columns"], fk["referred_table"])
                for fk in insp.get_foreign_keys("clicks")] == [(["link_id"], "links")]
        assert {i["name"] for i in insp.get_indexes("clicks")} == {"ix_clicks_link_id",
                                                                    "ix_clicks_ts"}
    finally:
        eng.dispose()
    with sqlite3.connect(path) as conn:
        conn.execute(
            "INSERT INTO clicks (link_id, ts, device, browser, os) "
            "SELECT id, '2026-01-01', 'desktop', 'Firefox', 'Linux' FROM links"
        )

    command.downgrade(cfg, "0002")
    assert _version(path) == "0002"
    assert "clicks" not in _tables(sync_url)
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT clicks FROM links WHERE code='old'").fetchone() == (5,)

    command.upgrade(cfg, "head")  # and back up again
    assert "clicks" in _tables(sync_url)


def test_upgrade_0004_and_downgrade_to_0003(tmp_path):
    path, url, sync_url = _urls(tmp_path)
    cfg = alembic_config(url)
    command.upgrade(cfg, "0003")
    with sqlite3.connect(path) as conn:
        conn.execute(
            "INSERT INTO links (code, url, clicks, created_at) "
            "VALUES ('old', 'https://old', 5, '2025-01-01')"
        )
        conn.execute(
            "INSERT INTO clicks (link_id, ts, device, browser, os) "
            "SELECT id, '2026-01-01', 'desktop', 'Firefox', 'Linux' FROM links"
        )
    assert "deleted_at" not in _columns(sync_url, "links")

    command.upgrade(cfg, "0004")
    assert _version(path) == "0004"
    assert "deleted_at" in _columns(sync_url, "links")
    eng = create_engine(sync_url)
    try:
        idx = {i["name"]: i for i in inspect(eng).get_indexes("links")}
        assert idx["ix_links_code"]["unique"] and "ix_links_owner_id" in idx
    finally:
        eng.dispose()
    with sqlite3.connect(path) as conn:  # survived the batch table rebuild, not deleted
        assert conn.execute(
            "SELECT clicks, deleted_at FROM links WHERE code='old'"
        ).fetchone() == (5, None)
        assert conn.execute("SELECT count(*) FROM clicks").fetchone() == (1,)
        conn.execute("UPDATE links SET deleted_at='2026-02-01' WHERE code='old'")

    command.downgrade(cfg, "0003")
    assert _version(path) == "0003"
    assert "deleted_at" not in _columns(sync_url, "links")
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT clicks FROM links WHERE code='old'").fetchone() == (5,)
        assert conn.execute("SELECT count(*) FROM clicks").fetchone() == (1,)

    command.upgrade(cfg, "head")  # and back up again
    assert "deleted_at" in _columns(sync_url, "links")


async def test_init_db_stamps_0004_for_pre_m5_dev_db(tmp_path):
    # A create_all dev DB from M4 (links.deleted_at, no domains): stamp 0004, then 0005.
    path, url, _ = _urls(tmp_path)
    await asyncio.to_thread(command.upgrade, alembic_config(url), "0004")
    with sqlite3.connect(path) as conn:
        conn.execute("DROP TABLE alembic_version")
        conn.execute(
            "INSERT INTO links (code, url, clicks, created_at) "
            "VALUES ('old', 'https://old', 5, '2025-01-01')"
        )
    assert await migrate(url) == "stamped 0004, upgraded"
    assert _version(path) == _head()
    with sqlite3.connect(path) as conn:
        assert conn.execute(
            "SELECT l.clicks, d.owner_id FROM links l JOIN domains d ON d.id = l.domain_id "
            "WHERE l.code='old'"
        ).fetchone() == (5, None)


def _seed_0004(path):
    with sqlite3.connect(path) as conn:
        conn.execute(
            "INSERT INTO users (email, password_hash, created_at) "
            "VALUES ('u@example.com', 'x', '2026-01-01')"
        )
        conn.executemany(
            "INSERT INTO links (code, url, clicks, created_at, owner_id, deleted_at) "
            "VALUES (?, ?, ?, '2025-01-01', ?, ?)",
            [("old", "https://old", 5, None, None), ("mine", "https://mine", 2, 1, None),
             ("gone", "https://gone", 0, 1, "2026-02-01")],
        )
        conn.execute(
            "INSERT INTO clicks (link_id, ts, device, browser, os) "
            "SELECT id, '2026-01-01', 'desktop', 'Firefox', 'Linux' FROM links"
        )


def _links(path) -> set[tuple]:
    with sqlite3.connect(path) as conn:
        return set(conn.execute(
            "SELECT code, url, clicks, owner_id, deleted_at IS NOT NULL FROM links"
        ).fetchall())


def test_upgrade_0005_and_downgrade_to_0004(tmp_path, monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("BASE_URL", "https://Short.Example:8443/")
    get_settings.cache_clear()
    try:
        path, url, sync_url = _urls(tmp_path)
        cfg = alembic_config(url)
        command.upgrade(cfg, "0004")
        _seed_0004(path)
        before = _links(path)

        command.upgrade(cfg, "0005")
        assert _version(path) == "0005"
        assert _links(path) == before  # codes, owners, counters and tombstones kept
        with sqlite3.connect(path) as conn:
            # the primary host is seeded from BASE_URL (lowercase, no port), verified
            [(dom_id, host, owner, verified, token)] = conn.execute(
                "SELECT id, hostname, owner_id, verified_at IS NOT NULL, verification_token "
                "FROM domains"
            ).fetchall()
            assert (host, owner, verified, token) == ("short.example", None, 1, None)
            assert conn.execute("SELECT DISTINCT domain_id FROM links").fetchall() == [(dom_id,)]
            assert conn.execute("SELECT count(*) FROM clicks").fetchone() == (3,)
            # NOT NULL domain_id, and codes unique per domain only
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute("INSERT INTO links (code, url, clicks, created_at) "
                             "VALUES ('nodom', 'https://x', 0, '2026-01-01')")
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute("INSERT INTO links (code, url, clicks, created_at, domain_id) "
                             "VALUES ('old', 'https://x', 0, '2026-01-01', ?)", (dom_id,))
            conn.execute("INSERT INTO domains (hostname, owner_id, verification_token, "
                         "created_at) VALUES ('go.example.com', 1, 't', '2026-01-01')")
            custom = conn.execute(
                "SELECT id FROM domains WHERE hostname='go.example.com'").fetchone()[0]
            conn.execute("INSERT INTO links (code, url, clicks, created_at, domain_id) "
                         "VALUES ('old', 'https://custom', 0, '2026-01-01', ?)", (custom,))
        eng = create_engine(sync_url)
        try:
            insp = inspect(eng)
            fks = {fk["referred_table"]: fk["constrained_columns"]
                   for fk in insp.get_foreign_keys("links")}
            assert fks == {"users": ["owner_id"], "domains": ["domain_id"]}
            assert not {i["name"]: i for i in insp.get_indexes("links")}["ix_links_code"][
                "unique"]
        finally:
            eng.dispose()

        # a link on a custom domain blocks the downgrade (its code would collide)
        with pytest.raises(RuntimeError, match="custom domains"):
            command.downgrade(cfg, "0004")
        assert _version(path) == "0005"
        with sqlite3.connect(path) as conn:
            conn.execute("DELETE FROM links WHERE url='https://custom'")

        command.downgrade(cfg, "0004")
        assert _version(path) == "0004"
        assert "domains" not in _tables(sync_url)
        assert "domain_id" not in _columns(sync_url, "links")
        assert _links(path) == before
        eng = create_engine(sync_url)
        try:
            assert {i["name"]: i for i in inspect(eng).get_indexes("links")}["ix_links_code"][
                "unique"]
        finally:
            eng.dispose()
        with sqlite3.connect(path) as conn:
            assert conn.execute("SELECT count(*) FROM clicks").fetchone() == (3,)

        command.upgrade(cfg, "head")  # and back up again
        assert _links(path) == before
    finally:
        get_settings.cache_clear()


M7_LINK_COLUMNS = {"password_hash", "max_clicks", "uses", "flagged_at", "flag_reason"}


def test_upgrade_0006_is_additive_and_downgrades_to_0005(tmp_path):
    path, url, sync_url = _urls(tmp_path)
    cfg = alembic_config(url)
    command.upgrade(cfg, "0005")
    old_insert = (  # exactly what the previous release's INSERT names: no M7 columns
        "INSERT INTO links (code, url, clicks, created_at, domain_id) "
        "SELECT '{code}', 'https://old', 5, '2025-01-01', id FROM domains WHERE owner_id IS NULL"
    )
    with sqlite3.connect(path) as conn:
        conn.execute(old_insert.format(code="before"))

    command.upgrade(cfg, "0006")
    assert _version(path) == "0006"
    assert M7_LINK_COLUMNS <= _columns(sync_url, "links")
    assert _columns(sync_url, "threat_urls") == {
        "id", "url_hash", "source", "threat", "fetched_at"
    }
    eng = create_engine(sync_url)
    try:
        idx = {i["name"]: i for i in inspect(eng).get_indexes("threat_urls")}
        assert idx["ix_threat_urls_url_hash"]["unique"]
    finally:
        eng.dispose()
    with sqlite3.connect(path) as conn:
        # Old code keeps working on the migrated table: its INSERT still succeeds and the
        # server default fills `uses`; existing rows are unprotected, unlimited, unflagged.
        conn.execute(old_insert.format(code="after"))
        rows = conn.execute(
            "SELECT code, clicks, uses, password_hash, max_clicks, flagged_at, flag_reason "
            "FROM links ORDER BY id"
        ).fetchall()
    assert rows == [("before", 5, 0, None, None, None, None),
                    ("after", 5, 0, None, None, None, None)]

    command.downgrade(cfg, "0005")
    assert _version(path) == "0005"
    assert "threat_urls" not in _tables(sync_url)
    assert not M7_LINK_COLUMNS & _columns(sync_url, "links")
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT count(*), sum(clicks) FROM links").fetchone() == (2, 10)
    command.upgrade(cfg, "head")  # and back up again


M8_USER_COLUMNS = {
    "email_verified_at", "password_changed_at", "is_admin", "totp_secret_enc",
    "totp_enabled_at", "totp_last_step",
}
async def test_init_db_pre_revocation_create_all_db_is_stamped_0007_and_gets_the_column(tmp_path):
    # A dev DB built by create_all before `users.sessions_valid_after` existed has
    # email_verified_at, so stamping head would skip 0008 and the app would crash on the column.
    path, url, sync_url = _urls(tmp_path)
    await asyncio.to_thread(command.upgrade, alembic_config(url), "0007")
    with sqlite3.connect(path) as conn:
        conn.execute("DROP TABLE alembic_version")
    assert "sessions_valid_after" not in _columns(sync_url, "users")
    assert await migrate(url) == "stamped 0007, upgraded"
    assert _version(path) == _head() == "0009"
    assert "sessions_valid_after" in _columns(sync_url, "users")


async def test_init_db_pre_session_gen_create_all_db_is_stamped_0008_and_gets_the_column(tmp_path):
    # A dev DB built by create_all before `users.session_gen` existed has sessions_valid_after,
    # so stamping head would skip 0009 and the app would crash on the column.
    path, url, sync_url = _urls(tmp_path)
    await asyncio.to_thread(command.upgrade, alembic_config(url), "0008")
    with sqlite3.connect(path) as conn:
        conn.execute("DROP TABLE alembic_version")
    assert "session_gen" not in _columns(sync_url, "users")
    assert await migrate(url) == "stamped 0008, upgraded"
    assert _version(path) == _head() == "0009"
    assert "session_gen" in _columns(sync_url, "users")


def test_upgrade_0009_adds_a_not_null_column_defaulting_to_0_and_downgrades(tmp_path):
    path, url, sync_url = _urls(tmp_path)
    cfg = alembic_config(url)
    command.upgrade(cfg, "0008")
    with sqlite3.connect(path) as conn:
        conn.execute(
            "INSERT INTO users (email, password_hash, created_at) VALUES ('a@example.com', 'x', '2026-01-01')"
        )
    command.upgrade(cfg, "head")
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT session_gen FROM users").fetchone() == (0,)
        # The previous release's INSERT names no new column and must keep working.
        conn.execute(
            "INSERT INTO users (email, password_hash, created_at) VALUES ('b@example.com', 'x', '2026-01-01')"
        )
        assert conn.execute("SELECT session_gen FROM users WHERE email='b@example.com'").fetchone() == (0,)
    info = {c["name"]: c for c in inspect(create_engine(sync_url)).get_columns("users")}
    assert info["session_gen"]["nullable"] is False
    command.downgrade(cfg, "0008")  # development only
    assert "session_gen" not in _columns(sync_url, "users")
    command.upgrade(cfg, "head")


def test_upgrade_0008_adds_a_nullable_column_and_downgrades(tmp_path):
    path, url, sync_url = _urls(tmp_path)
    cfg = alembic_config(url)
    command.upgrade(cfg, "0007")
    with sqlite3.connect(path) as conn:
        conn.execute(
            "INSERT INTO users (email, password_hash, created_at) VALUES ('a@example.com', 'x', '2026-01-01')"
        )
    command.upgrade(cfg, "head")
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT sessions_valid_after FROM users").fetchone() == (None,)
        # The previous release's INSERT names no new column and must keep working.
        conn.execute(
            "INSERT INTO users (email, password_hash, created_at) VALUES ('b@example.com', 'x', '2026-01-01')"
        )
    command.downgrade(cfg, "0007")  # development only
    assert "sessions_valid_after" not in _columns(sync_url, "users")
    command.upgrade(cfg, "head")


M8_TABLES = {"api_keys", "user_tokens", "recovery_codes", "reports"}


async def test_init_db_m7_create_all_db_is_stamped_0006_and_gets_m8(tmp_path):
    # An M7 dev DB built by create_all has links.uses but NOT users.email_verified_at, so
    # stamping head would skip 0007 and the app would crash on the missing columns. It is
    # stamped 0006 instead, and 0007 tolerates tables that M8's create_all already made.
    path, url, sync_url = _urls(tmp_path)
    await asyncio.to_thread(command.upgrade, alembic_config(url), "0006")
    with sqlite3.connect(path) as conn:
        conn.execute("DROP TABLE alembic_version")
        conn.execute("CREATE TABLE api_keys (id INTEGER PRIMARY KEY)")  # a stray M8 table
    assert "email_verified_at" not in _columns(sync_url, "users")

    assert await migrate(url) == "stamped 0006, upgraded"
    assert _version(path) == _head()
    assert M8_USER_COLUMNS <= _columns(sync_url, "users")
    assert {"disabled_at", "disabled_reason"} <= _columns(sync_url, "links")
    assert M8_TABLES <= _tables(sync_url)


def test_upgrade_0007_backfills_verification_and_is_additive(tmp_path):
    path, url, sync_url = _urls(tmp_path)
    cfg = alembic_config(url)
    command.upgrade(cfg, "0006")
    with sqlite3.connect(path) as conn:
        conn.executemany(
            "INSERT INTO users (email, password_hash, created_at) VALUES (?, 'x', ?)",
            [("a@example.com", "2026-01-02 03:04:05"), ("b@example.com", "2026-02-03 04:05:06")],
        )

    command.upgrade(cfg, "0007")
    assert _version(path) == "0007"
    with sqlite3.connect(path) as conn:
        # Existing users count as verified from the day they registered; nobody is admin.
        rows = conn.execute(
            "SELECT email, email_verified_at = created_at, is_admin, password_changed_at, "
            "totp_enabled_at FROM users ORDER BY id"
        ).fetchall()
        assert rows == [("a@example.com", 1, 0, None, None), ("b@example.com", 1, 0, None, None)]

        # The M7 release is still running against this schema until promotion: its INSERTs
        # name none of the new columns and must keep working.
        conn.execute(
            "INSERT INTO users (email, password_hash, created_at) "
            "VALUES ('m7@example.com', 'x', '2026-03-01')"
        )
        conn.execute(
            "INSERT INTO links (code, url, clicks, created_at, domain_id) "
            "SELECT 'old', 'https://old', 0, '2026-03-01', id FROM domains WHERE owner_id IS NULL"
        )
        # ...and what M7 inserts is "unverified" (NULL), the one legacy case.
        assert conn.execute(
            "SELECT email_verified_at, is_admin FROM users WHERE email='m7@example.com'"
        ).fetchone() == (None, 0)
        assert conn.execute(
            "SELECT disabled_at, disabled_reason FROM links WHERE code='old'"
        ).fetchone() == (None, None)

    assert M8_USER_COLUMNS <= _columns(sync_url, "users")
    assert M8_TABLES <= _tables(sync_url)
    eng = create_engine(sync_url)
    try:
        insp = inspect(eng)
        assert {i["name"]: i["unique"] for i in insp.get_indexes("api_keys")} == {
            "ix_api_keys_user_id": 0, "ix_api_keys_key_hash": 1,
        }
        assert {u["name"] for u in insp.get_unique_constraints("reports")} == {"uq_reports_dedupe"}
    finally:
        eng.dispose()

    command.downgrade(cfg, "0006")  # development only
    assert _version(path) == "0006"
    assert not M8_TABLES & _tables(sync_url)
    assert not M8_USER_COLUMNS & _columns(sync_url, "users")
    assert not {"disabled_at", "disabled_reason"} & _columns(sync_url, "links")
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT count(*) FROM users").fetchone() == (3,)
    command.upgrade(cfg, "head")  # and back up again
