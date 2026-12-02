"""Vercel build step for the backend service (`[tool.vercel.scripts] build` in pyproject.toml):
run Alembic migrations once per deployment instead of on every cold start.

URL: DATABASE_URL_UNPOOLED (Neon's direct connection; DDL through PgBouncer is fragile),
else POSTGRES_URL_NON_POOLING, else DATABASE_URL.

- No database URL at build time: prints a loud warning and exits 0, so the deployment still
  builds; then run the migrations by hand (see README, "Deploy on Vercel"). Set
  MIGRATIONS_REQUIRED=true to fail the build instead.
- SKIP_BUILD_MIGRATIONS=true skips the step on purpose (e.g. previews sharing a database).
- A migration that fails against a configured database fails the build: deploying code on
  an old schema would break at runtime.
"""

import asyncio
import os
import sys

from .init_db import migrate

TRUE = {"1", "true", "yes", "on"}
URL_VARS = ("DATABASE_URL_UNPOOLED", "POSTGRES_URL_NON_POOLING", "DATABASE_URL")


def _flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in TRUE


def build_url(env: dict[str, str] | None = None) -> tuple[str, str] | None:
    """(env var name, URL) of the database to migrate, or None."""
    env = os.environ if env is None else env
    for name in URL_VARS:
        if env.get(name, "").strip():
            return name, env[name].strip()
    return None


def main() -> int:
    if _flag("SKIP_BUILD_MIGRATIONS"):
        print("vercel_build: SKIP_BUILD_MIGRATIONS is set; migrations NOT run")
        return 0
    found = build_url()
    if found is None:
        msg = (
            "vercel_build: WARNING: no DATABASE_URL / DATABASE_URL_UNPOOLED at build time; "
            "migrations were NOT run. Expose the database env vars to the build, or run "
            "`python -m app.init_db --force` against the database by hand."
        )
        print(msg, file=sys.stderr)
        return 1 if _flag("MIGRATIONS_REQUIRED") else 0
    name, url = found
    if url.startswith("sqlite"):
        print(f"vercel_build: {name} is SQLite; nothing to migrate on Vercel", file=sys.stderr)
        return 1 if _flag("MIGRATIONS_REQUIRED") else 0
    print(f"vercel_build: migrating via {name}")
    action = asyncio.run(migrate(url, attempts=5))
    print(f"vercel_build: database ready ({action})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
