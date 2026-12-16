"""Migrate the database once before starting multiple workers: python -m app.init_db

Uses DATABASE_URL_UNPOOLED when set (DDL should not go through PgBouncer), else
DATABASE_URL. Skipped when RUN_MIGRATIONS_ON_STARTUP is off (the default on Vercel, where
app.vercel_build migrates at build time); `--force` runs it anyway (manual fallback).

Runs `alembic upgrade head`. Databases created before migrations existed (no
`alembic_version` table) are stamped first so their tables aren't re-created:
- only `links` (a v0.1 DB)            -> stamp 0001, then upgrade
- `users` too, no `clicks` (dev DB from create_all, pre-M2) -> stamp 0002, then upgrade
- `clicks` too, no `links.deleted_at` (pre-M4 dev DB)    -> stamp 0003, then upgrade
- `links.deleted_at` too, no `domains` (pre-M5 dev DB)   -> stamp 0004, then upgrade
- `domains` too, no `threat_urls` (pre-M7 dev DB)        -> stamp 0005, then upgrade
- `threat_urls` too, no `users.email_verified_at` (M7 dev DB) -> stamp 0006, then upgrade
- `users.email_verified_at` too, no `users.sessions_valid_after` -> stamp 0007, then upgrade
- `users.sessions_valid_after` too, no `users.session_gen` -> stamp 0008, then upgrade
- `users.session_gen` too (a current dev DB from create_all) -> stamp head

Revision 0005 seeds the primary domain from BASE_URL; the app re-checks that row against
the current BASE_URL at every startup (service.ensure_primary_domain).
"""

import asyncio
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect
from sqlalchemy.exc import InterfaceError, OperationalError

from .config import get_settings
from .db import Database

BACKEND_DIR = Path(__file__).resolve().parent.parent
BASELINE = "0001"


def alembic_config(url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))  # configparser escaping
    return cfg


async def table_names(db: Database) -> set[str]:
    async with db.engine.connect() as conn:
        return set(await conn.run_sync(lambda c: inspect(c).get_table_names()))


async def column_names(db: Database, table: str) -> set[str]:
    async with db.engine.connect() as conn:
        return {
            c["name"] for c in await conn.run_sync(lambda c: inspect(c).get_columns(table))
        }


async def wait_for_db(db: Database, attempts: int = 30, delay: float = 1.0) -> set[str]:
    for _ in range(attempts):  # wait for the database to come up
        try:
            return await table_names(db)
        except (OSError, OperationalError, InterfaceError):
            await asyncio.sleep(delay)
    raise SystemExit("database not reachable")


async def migrate(url: str, attempts: int = 30) -> str:
    """Bring the DB at `url` to head. Returns what was done (for logs/tests)."""
    db = Database(url)
    try:
        tables = await wait_for_db(db, attempts)
        link_cols = await column_names(db, "links") if "links" in tables else set()
        user_cols = await column_names(db, "users") if "users" in tables else set()
    finally:
        await db.dispose()

    cfg = alembic_config(url)
    # env.py calls asyncio.run(), which can't run inside this loop -> use a thread.
    action = "upgraded"
    if "alembic_version" not in tables:
        # Decide on a links COLUMN, not on the threat_urls table: create_all (dev startup)
        # creates missing tables but never adds columns to an existing one, so a pre-M7 DB
        # started once with the M7 app has threat_urls but still lacks the M7 columns. The
        # same holds one level up for M8: `users.email_verified_at` is the sentinel that
        # tells an M8 create_all DB (stamp head) from an M7 one (stamp 0006, so 0007 adds the
        # new columns; its table creation tolerates tables create_all already made).
        if "uses" in link_cols:
            if "session_gen" in user_cols:
                await asyncio.to_thread(command.stamp, cfg, "head")
                action = "stamped head"
            elif "sessions_valid_after" in user_cols:
                await asyncio.to_thread(command.stamp, cfg, "0008")
                action = "stamped 0008, upgraded"
            elif "email_verified_at" in user_cols:
                await asyncio.to_thread(command.stamp, cfg, "0007")
                action = "stamped 0007, upgraded"
            else:
                await asyncio.to_thread(command.stamp, cfg, "0006")
                action = "stamped 0006, upgraded"
        elif "domains" in tables:
            await asyncio.to_thread(command.stamp, cfg, "0005")
            action = "stamped 0005, upgraded"
        elif "deleted_at" in link_cols:
            await asyncio.to_thread(command.stamp, cfg, "0004")
            action = "stamped 0004, upgraded"
        elif "clicks" in tables:
            await asyncio.to_thread(command.stamp, cfg, "0003")
            action = "stamped 0003, upgraded"
        elif "users" in tables:
            await asyncio.to_thread(command.stamp, cfg, "0002")
            action = "stamped 0002, upgraded"
        elif "links" in tables:
            await asyncio.to_thread(command.stamp, cfg, BASELINE)
            action = f"stamped {BASELINE}, upgraded"
    await asyncio.to_thread(command.upgrade, cfg, "head")
    return action


async def main(force: bool = False) -> None:
    settings = get_settings()
    if not (force or settings.run_migrations_on_startup):
        print("migrations skipped (RUN_MIGRATIONS_ON_STARTUP is off; use --force to run)")
        return
    action = await migrate(settings.migration_url)
    print(f"database ready ({action})")


if __name__ == "__main__":
    import sys

    asyncio.run(main(force="--force" in sys.argv[1:]))
