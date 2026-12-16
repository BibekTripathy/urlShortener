"""users.session_gen: a per-user session generation counter (closes the same-second gap)

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-16

PRODUCTION SAFETY. Strictly additive, like 0006 to 0008: one new column on `users`, NOT NULL
with a server default of 0, so the previous release's INSERTs (which do not name it) keep
working and rolling the *code* back is safe. On PostgreSQL, ADD COLUMN with a constant
default is a metadata-only change (no table rewrite). Nothing is dropped, renamed or
backfilled. The ALTER needs a brief ACCESS EXCLUSIVE lock on `users`, so on PostgreSQL the
wait is capped (see 0006 for the reasoning). Downgrading the schema is for development only.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        # SET LOCAL: only for this migration transaction (env.py runs one transaction).
        op.execute("SET LOCAL lock_timeout = '3s'")
    with op.batch_alter_table("users") as batch:
        batch.add_column(
            sa.Column("session_gen", sa.Integer(), nullable=False, server_default="0")
        )


def downgrade() -> None:
    # Development only; production never downgrades (additive-only policy).
    with op.batch_alter_table("users") as batch:
        batch.drop_column("session_gen")
