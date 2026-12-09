from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

from sqlalchemy import event
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from .models import Base

ASYNC_PG = "postgresql+asyncpg"
# libpq sslmode -> asyncpg `ssl` (asyncpg accepts the same mode names).
SSL_MODES = {"disable", "allow", "prefer", "require", "verify-ca", "verify-full"}
# libpq-only params asyncpg would reject as unknown keyword arguments.
DROPPED_PARAMS = ("sslmode", "channel_binding", "pgbouncer", "connect_timeout",
                  "application_name")
TRUE = {"1", "true", "yes", "on"}


def _pgbouncer_name() -> str:
    # Unique names: PgBouncer may hand our next statement to another server connection.
    return f"__asyncpg_{uuid4()}__"


def prepare_database_url(
    url: str, pgbouncer: bool | None = None
) -> tuple[str, dict[str, Any]]:
    """Normalise a database URL for SQLAlchemy + asyncpg. Returns (url, connect_args).

    - `postgres://` / `postgresql://` (Heroku/Neon/Vercel style) -> `postgresql+asyncpg://`.
    - libpq query params asyncpg doesn't understand are translated or dropped:
      `sslmode` -> `ssl`, `connect_timeout` -> `timeout`, `application_name` ->
      `server_settings`; `channel_binding` is dropped (asyncpg authenticates with
      SCRAM-SHA-256 without channel binding, which Neon accepts).
    - PgBouncer (`pgbouncer=True`, a `?pgbouncer=true` URL, or a Neon `-pooler` host when
      `pgbouncer` is None): asyncpg's statement cache and SQLAlchemy's prepared statement
      cache are disabled and statement names made unique, as transaction pooling requires.
    Other URLs (sqlite, other drivers) are returned unchanged.
    """
    u = make_url(url)
    if u.drivername in ("postgres", "postgresql"):
        u = u.set(drivername=ASYNC_PG)
    if u.drivername != ASYNC_PG:
        return url, {}

    q = {k: (v[-1] if isinstance(v, tuple) else v) for k, v in u.query.items()}
    args: dict[str, Any] = {}
    sslmode = q.get("sslmode", "").lower()
    if sslmode in SSL_MODES and "ssl" not in q:
        args["ssl"] = sslmode
    if q.get("connect_timeout"):
        try:
            args["timeout"] = float(q["connect_timeout"])
        except ValueError:
            pass
    if q.get("application_name"):
        args["server_settings"] = {"application_name": q["application_name"]}
    if pgbouncer is None:
        pgbouncer = q.get("pgbouncer", "").lower() in TRUE or "-pooler." in (u.host or "")
    if pgbouncer:
        args.update(
            statement_cache_size=0,  # asyncpg
            prepared_statement_cache_size=0,  # SQLAlchemy's asyncpg adapter
            prepared_statement_name_func=_pgbouncer_name,
        )
    u = u.difference_update_query(DROPPED_PARAMS)
    return u.render_as_string(hide_password=False), args


def fix_sqlite_transactions(engine) -> None:
    """pysqlite/aiosqlite only emit BEGIN lazily (before DML), so a SAVEPOINT can open the
    outer transaction itself and its RELEASE then commits everything. Take over transaction
    control (SQLAlchemy's documented workaround) so `session.begin_nested()` behaves as on
    PostgreSQL."""

    @event.listens_for(engine.sync_engine, "connect")
    def _no_implicit_begin(dbapi_connection, _record) -> None:
        dbapi_connection.isolation_level = None

    @event.listens_for(engine.sync_engine, "begin")
    def _explicit_begin(conn) -> None:
        conn.exec_driver_sql("BEGIN")


def make_engine(url: str, pgbouncer: bool | None = None, null_pool: bool = False):
    url, connect_args = prepare_database_url(url, pgbouncer)
    kw: dict[str, Any] = {"connect_args": connect_args} if connect_args else {}
    if null_pool:
        kw["poolclass"] = NullPool  # serverless: no idle connections held per instance
    elif not url.startswith("sqlite"):
        kw["pool_pre_ping"] = True
    # hide_parameters: a DB error message would otherwise end in `[parameters: (...)]`, i.e. the
    # bound emails and hashes, and the catch-all handler logs it.
    return create_async_engine(url, hide_parameters=True, **kw)


class Database:
    def __init__(
        self, url: str, pgbouncer: bool | None = None, null_pool: bool = False
    ) -> None:
        self.engine = make_engine(url, pgbouncer, null_pool)
        if url.startswith("sqlite"):
            fix_sqlite_transactions(self.engine)
        self.sessionmaker = async_sessionmaker(self.engine, expire_on_commit=False)

    async def create_all(self) -> None:
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def session(self) -> AsyncIterator[AsyncSession]:
        async with self.sessionmaker() as s:
            yield s

    async def dispose(self) -> None:
        await self.engine.dispose()
