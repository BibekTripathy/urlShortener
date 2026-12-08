"""links access control + threat flags; threat_urls table

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-07

PRODUCTION SAFETY. On Vercel this runs at *build* time, while the previous release is still
serving traffic from the same database. So this revision is strictly additive:
- a new table (`threat_urls`), which old code never reads;
- new `links` columns that are either nullable or NOT NULL with a server default (`uses`),
  so the old code's INSERTs (which don't name them) still succeed.
No column is dropped or renamed. On PostgreSQL 11+ `ADD COLUMN ... DEFAULT 0 NOT NULL` is a
metadata-only change (no table rewrite); the ALTER still needs a brief ACCESS EXCLUSIVE lock,
so we cap the wait with `lock_timeout`: if a long transaction holds `links`, the build fails
fast and can be retried, instead of queueing every redirect behind the ALTER. 3 s, not more:
while the ALTER waits for its lock, every new query on `links` (each redirect's SELECT)
queues behind it, so the timeout is also the longest stall live traffic can see.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LINK_COLUMNS = ("password_hash", "max_clicks", "uses", "flagged_at", "flag_reason")


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        # SET LOCAL: only for this migration transaction (env.py runs one transaction).
        op.execute("SET LOCAL lock_timeout = '3s'")

    # A dev database started once with the M7 app before migrating already has this table:
    # create_all adds missing tables (never columns). Skip it then; the columns below are
    # what such a database is missing.
    if not sa.inspect(op.get_bind()).has_table("threat_urls"):
        op.create_table(
            "threat_urls",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("url_hash", sa.String(length=64), nullable=False),
            sa.Column("source", sa.String(length=32), nullable=False),
            sa.Column("threat", sa.String(length=64), nullable=False),
            sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_threat_urls_url_hash", "threat_urls", ["url_hash"], unique=True)

    with op.batch_alter_table("links") as batch:
        batch.add_column(sa.Column("password_hash", sa.String(length=255), nullable=True))
        batch.add_column(sa.Column("max_clicks", sa.Integer(), nullable=True))
        # server_default: existing rows get 0 and old code's INSERTs (no `uses`) still work.
        batch.add_column(
            sa.Column("uses", sa.Integer(), nullable=False, server_default=sa.text("0"))
        )
        batch.add_column(sa.Column("flagged_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("flag_reason", sa.String(length=255), nullable=True))


def downgrade() -> None:
    # Drops the passwords / click limits / flags: downgrading makes protected links public
    # again. Only for development; production never downgrades past a live release.
    with op.batch_alter_table("links") as batch:
        for name in reversed(LINK_COLUMNS):
            batch.drop_column(name)
    op.drop_index("ix_threat_urls_url_hash", table_name="threat_urls")
    op.drop_table("threat_urls")
