"""Vercel deploy support: DB URL normalisation, serverless defaults, direct click mode,
Vercel host aliases, init_db / build-time migrations."""

import pytest
from conftest import link_id, login_as, make_client, make_settings
from sqlalchemy import select
from sqlalchemy.pool import NullPool

from app import init_db, vercel_build
from app.config import Settings
from app.db import Database, prepare_database_url
from app.models import Click, Link

NEON_POOLED = (
    "postgres://neondb_owner:p%40ss%2Fw0rd@ep-cool-name-123456-pooler.eu-central-1.aws.neon.tech"
    "/neondb?sslmode=require&channel_binding=require"
)
NEON_DIRECT = NEON_POOLED.replace("-pooler", "")
FIREFOX_UA = "Mozilla/5.0 (X11; Linux x86_64; rv:130.0) Gecko/20100101 Firefox/130.0"
BOT_UA = "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"


# --- URL normalisation -------------------------------------------------------------------

def test_neon_pooled_url_is_normalised_for_asyncpg():
    url, args = prepare_database_url(NEON_POOLED)
    assert url == (
        "postgresql+asyncpg://neondb_owner:p%40ss%2Fw0rd@"
        "ep-cool-name-123456-pooler.eu-central-1.aws.neon.tech/neondb"
    )  # libpq-only params stripped, password escaping kept
    assert args["ssl"] == "require"
    assert args["statement_cache_size"] == 0
    assert args["prepared_statement_cache_size"] == 0
    a, b = args["prepared_statement_name_func"](), args["prepared_statement_name_func"]()
    assert a != b and a.startswith("__asyncpg_")


def test_neon_direct_url_keeps_statement_caches():
    url, args = prepare_database_url(NEON_DIRECT)
    assert url.startswith("postgresql+asyncpg://") and "?" not in url
    assert args == {"ssl": "require"}


@pytest.mark.parametrize("scheme", ["postgres", "postgresql", "postgresql+asyncpg"])
def test_schemes(scheme):
    url, args = prepare_database_url(f"{scheme}://u:p@db:5432/shrt")
    assert url == "postgresql+asyncpg://u:p@db:5432/shrt"
    assert args == {}


def test_pgbouncer_setting_overrides_detection():
    _, args = prepare_database_url(NEON_POOLED, pgbouncer=False)
    assert "statement_cache_size" not in args
    _, args = prepare_database_url("postgresql://u:p@db/x", pgbouncer=True)
    assert args["statement_cache_size"] == 0
    url, args = prepare_database_url("postgresql://u:p@db/x?pgbouncer=true")
    assert url == "postgresql+asyncpg://u:p@db/x" and args["prepared_statement_cache_size"] == 0


def test_other_libpq_params_translated():
    url, args = prepare_database_url(
        "postgresql://u:p@db/x?sslmode=verify-full&connect_timeout=10"
        "&application_name=shrt&target_session_attrs=read-write"
    )
    assert url == "postgresql+asyncpg://u:p@db/x?target_session_attrs=read-write"
    assert args == {
        "ssl": "verify-full", "timeout": 10.0, "server_settings": {"application_name": "shrt"}
    }


def test_explicit_asyncpg_ssl_param_wins():
    url, args = prepare_database_url("postgresql+asyncpg://u:p@db/x?ssl=require&sslmode=disable")
    assert url == "postgresql+asyncpg://u:p@db/x?ssl=require"
    assert "ssl" not in args


def test_sqlite_unchanged():
    assert prepare_database_url("sqlite+aiosqlite:///./dev.db") == (
        "sqlite+aiosqlite:///./dev.db", {}
    )


async def test_database_pool_choice():
    db = Database(NEON_POOLED, null_pool=True)  # no connection is opened
    assert isinstance(db.engine.pool, NullPool)
    assert db.engine.url.drivername == "postgresql+asyncpg"
    await db.dispose()
    db = Database("postgresql://u:p@db/x")
    assert not isinstance(db.engine.pool, NullPool)
    await db.dispose()


# --- settings ----------------------------------------------------------------------------

def test_default_settings_unchanged_outside_vercel():
    s = Settings(secret_key="k")
    assert (s.auto_create_tables, s.run_migrations_on_startup) == (True, True)
    assert (s.click_mode, s.db_pool, s.db_pgbouncer) == ("buffered", "queue", None)
    assert s.primary_host_aliases("sho.rt") == set()


def test_vercel_defaults():
    s = Settings(secret_key="k", vercel=True)
    assert (s.auto_create_tables, s.run_migrations_on_startup) == (False, False)
    assert (s.click_mode, s.db_pool) == ("direct", "null")
    # explicit values still win
    s = Settings(secret_key="k", vercel=True, click_mode="buffered", db_pool="queue",
                 run_migrations_on_startup=True)
    assert (s.click_mode, s.db_pool, s.run_migrations_on_startup) == ("buffered", "queue", True)


def test_vercel_env_vars(monkeypatch):
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.setenv("VERCEL_URL", "shrt-abc123-team.vercel.app")
    monkeypatch.setenv("VERCEL_PROJECT_PRODUCTION_URL", "shrt.vercel.app")
    monkeypatch.delenv("BASE_URL", raising=False)
    s = Settings(secret_key="k")
    assert s.vercel and s.click_mode == "direct"
    # BASE_URL defaults to the production host, never the per-deployment one
    assert s.base_url == "https://shrt.vercel.app"
    assert s.primary_host_aliases("shrt.vercel.app") == {"shrt-abc123-team.vercel.app"}
    s = Settings(secret_key="k", base_url="https://sho.rt")
    assert s.base_url == "https://sho.rt"
    assert s.primary_host_aliases("sho.rt") == {"shrt-abc123-team.vercel.app", "shrt.vercel.app"}


def test_migration_url_prefers_unpooled():
    s = Settings(secret_key="k", database_url=NEON_POOLED)
    assert s.migration_url == NEON_POOLED
    s = Settings(secret_key="k", database_url=NEON_POOLED, database_url_unpooled=NEON_DIRECT)
    assert s.migration_url == NEON_DIRECT


# --- direct click mode -------------------------------------------------------------------

async def _clicks(app, lid):
    async with app.state.db.sessionmaker() as s:
        rows = list(await s.scalars(select(Click).where(Click.link_id == lid)))
        counter = await s.scalar(select(Link.clicks).where(Link.id == lid))
    return rows, counter


async def test_direct_mode_writes_click_after_response(tmp_path):
    async with make_client(make_settings(tmp_path, click_mode="direct")) as c:
        await login_as(c)
        code = (await c.post("/api/v1/links", json={"url": "https://e.com"})).json()["code"]
        lid = await link_id(c.app, code)
        r = await c.get(f"/{code}?src=QR", headers={"user-agent": FIREFOX_UA})
        assert r.status_code == 302 and r.headers["location"] == "https://e.com"
        rows, counter = await _clicks(c.app, lid)
        assert counter == 1 and len(rows) == 1 and rows[0].source == "qr"
        assert await c.app.state.clicks.pending(lid) == 0  # nothing buffered

        assert (await c.get(f"/{code}", headers={"user-agent": BOT_UA})).status_code == 302
        rows, counter = await _clicks(c.app, lid)
        assert counter == 1  # bot: row recorded, not counted
        assert sorted(r.device for r in rows) == ["bot", "desktop"]
        assert (await c.get(f"/api/v1/links/{code}")).json()["clicks"] == 1
        stats = (await c.get(f"/api/v1/links/{code}/stats")).json()
        assert (stats["total"], stats["bots"]) == (1, 1)


async def test_direct_mode_click_for_vanished_link_is_dropped(tmp_path):
    from app.clicks import ClickEvent, write_click

    async with make_client(make_settings(tmp_path, click_mode="direct")) as c:
        await write_click(ClickEvent(99999), c.app.state.db.sessionmaker)  # no error
        rows, _ = await _clicks(c.app, 99999)
        assert rows == []


async def test_buffered_mode_still_buffers(tmp_path):
    settings = make_settings(tmp_path, click_flush_seconds=3600)
    assert settings.click_mode == "buffered"
    async with make_client(settings) as c:
        await login_as(c)
        code = (await c.post("/api/v1/links", json={"url": "https://e.com"})).json()["code"]
        lid = await link_id(c.app, code)
        await c.get(f"/{code}")
        rows, counter = await _clicks(c.app, lid)
        assert (rows, counter) == ([], 0)
        assert await c.app.state.clicks.pending(lid) == 1


# --- Vercel host aliases -----------------------------------------------------------------

def vercel_settings(tmp_path, **kw):
    return make_settings(
        tmp_path, vercel=True, auto_create_tables=True,
        vercel_url="shrt-abc123-team.vercel.app",
        vercel_branch_url="shrt-git-dev-team.vercel.app",
        vercel_project_production_url="shrt.vercel.app", **kw,
    )


@pytest.mark.parametrize(
    "host", ["shrt-abc123-team.vercel.app", "shrt-git-dev-team.vercel.app", "SHRT.vercel.app"]
)
async def test_vercel_hosts_serve_primary_links(tmp_path, host):
    async with make_client(vercel_settings(tmp_path)) as c:
        await login_as(c)
        code = (await c.post("/api/v1/links", json={"url": "https://e.com"})).json()["code"]
        r = await c.get(f"/{code}", headers={"host": host})
        assert r.status_code == 302 and r.headers["location"] == "https://e.com"
        assert (await c.get(f"/{code}", headers={"host": "other.example"})).status_code == 404
        # the API stays reachable on an alias host (it's not a custom domain)
        assert (await c.get("/api/v1/auth/me", headers={"host": host})).status_code == 200
        lid = await link_id(c.app, code)
        rows, counter = await _clicks(c.app, lid)
        assert counter == 1 and len(rows) == 1


async def test_vercel_hosts_not_aliases_off_vercel(tmp_path):
    settings = make_settings(tmp_path, vercel_url="shrt-abc123-team.vercel.app")
    async with make_client(settings) as c:
        await login_as(c)
        code = (await c.post("/api/v1/links", json={"url": "https://e.com"})).json()["code"]
        r = await c.get(f"/{code}", headers={"host": "shrt-abc123-team.vercel.app"})
        assert r.status_code == 404


async def test_vercel_hosts_are_own_hosts(tmp_path):
    async with make_client(vercel_settings(tmp_path)) as c:
        await login_as(c)
        r = await c.post("/api/v1/links", json={"url": "https://shrt.vercel.app/abc"})
        assert r.status_code == 422  # redirect loop
        r = await c.post("/api/v1/domains", json={"hostname": "shrt-git-dev-team.vercel.app"})
        assert r.status_code == 422
        # not custom domains: Caddy's `ask` endpoint doesn't allow them
        r = await c.get("/api/v1/domains/allowed", params={"domain": "shrt.vercel.app"})
        assert r.status_code == 404


async def test_custom_domain_target_setting(tmp_path):
    settings = make_settings(tmp_path, custom_domain_target="cname.vercel-dns.com")
    async with make_client(settings) as c:
        await login_as(c)
        r = await c.post("/api/v1/domains", json={"hostname": "go.example.com"})
        assert r.status_code == 201 and r.json()["cname_target"] == "cname.vercel-dns.com"


# --- migrations: startup flag and build step ---------------------------------------------

async def test_init_db_respects_startup_flag(tmp_path, monkeypatch, capsys):
    called = []

    async def fake_migrate(url, attempts=30):
        called.append(url)
        return "upgraded"

    monkeypatch.setattr(init_db, "migrate", fake_migrate)
    settings = Settings(secret_key="k", vercel=True, database_url=NEON_POOLED,
                        database_url_unpooled=NEON_DIRECT)
    monkeypatch.setattr(init_db, "get_settings", lambda: settings)
    await init_db.main()
    assert called == [] and "skipped" in capsys.readouterr().out
    await init_db.main(force=True)
    assert called == [NEON_DIRECT]  # DDL over the direct connection


def test_build_url_precedence():
    assert vercel_build.build_url({}) is None
    assert vercel_build.build_url({"DATABASE_URL": "postgres://a"}) == (
        "DATABASE_URL", "postgres://a"
    )
    env = {"DATABASE_URL": "postgres://pooled", "DATABASE_URL_UNPOOLED": "postgres://direct"}
    assert vercel_build.build_url(env) == ("DATABASE_URL_UNPOOLED", "postgres://direct")


@pytest.fixture
def clean_env(monkeypatch):
    for name in (*vercel_build.URL_VARS, "SKIP_BUILD_MIGRATIONS", "MIGRATIONS_REQUIRED"):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_build_without_database_warns_but_passes(clean_env, capsys):
    assert vercel_build.main() == 0
    assert "migrations were NOT run" in capsys.readouterr().err
    clean_env.setenv("MIGRATIONS_REQUIRED", "true")
    assert vercel_build.main() == 1


def test_build_migrates_unpooled(clean_env, capsys):
    called = []

    async def fake_migrate(url, attempts=30):
        called.append((url, attempts))
        return "upgraded"

    clean_env.setattr(vercel_build, "migrate", fake_migrate)
    clean_env.setenv("DATABASE_URL", NEON_POOLED)
    clean_env.setenv("DATABASE_URL_UNPOOLED", NEON_DIRECT)
    assert vercel_build.main() == 0
    assert called == [(NEON_DIRECT, 5)]
    clean_env.setenv("SKIP_BUILD_MIGRATIONS", "1")
    assert vercel_build.main() == 0 and len(called) == 1


async def test_build_runs_real_migrations_on_sqlite_file(tmp_path):
    # the migrate() the build step calls brings a fresh DB to head
    url = f"sqlite+aiosqlite:///{tmp_path}/build.db"
    assert await init_db.migrate(url, attempts=1) == "upgraded"
    db = Database(url)
    try:
        assert "alembic_version" in await init_db.table_names(db)
    finally:
        await db.dispose()


async def test_vercel_login_rate_limit_keys_on_real_ip(tmp_path):
    settings = vercel_settings(tmp_path, login_rate_limit_per_minute=2)
    async with make_client(settings) as c:
        body = {"email": "nobody@example.com", "password": "wrong password!!"}
        for ip in ("203.0.113.1", "203.0.113.1"):
            r = await c.post("/api/v1/auth/login", json=body, headers={"x-real-ip": ip})
            assert r.status_code == 401
        # the per-email bucket is spent too, so use a new email from a new IP
        body["email"] = "other@example.com"
        r = await c.post("/api/v1/auth/login", json=body, headers={"x-real-ip": "203.0.113.2"})
        assert r.status_code == 401  # a different IP has its own bucket
        r = await c.post("/api/v1/auth/login", json=body, headers={"x-real-ip": "203.0.113.1"})
        assert r.status_code == 429
