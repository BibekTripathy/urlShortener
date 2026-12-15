"""users.sessions_valid_after: revocable sessions ("log out everywhere")

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-15

PRODUCTION SAFETY. Strictly additive, like 0006 and 0007: one new NULLable column on `users`
that the previous release never reads or writes, so its INSERTs and UPDATEs keep working and
rolling the *code* back is safe. NULL means "no session was ever revoked". Nothing is dropped,
renamed or backfilled. The ALTER needs a brief ACCESS EXCLUSIVE lock on `users`, so on
PostgreSQL the wait is capped (see 0006 for the reasoning). Downgrading the schema is for
development only.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        # SET LOCAL: only for this migration transaction (env.py runs one transaction).
        op.execute("SET LOCAL lock_timeout = '3s'")
    with op.batch_alter_table("users") as batch:
        batch.add_column(sa.Column("sessions_valid_after", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    # Development only; production never downgrades (additive-only policy).
    with op.batch_alter_table("users") as batch:
        batch.drop_column("sessions_valid_after")
