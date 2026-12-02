"""clicks table (per-redirect analytics rows)

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "clicks",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("link_id", sa.Integer(), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("referrer_host", sa.String(length=255), nullable=True),
        sa.Column("device", sa.String(length=16), nullable=False),
        sa.Column("browser", sa.String(length=32), nullable=False),
        sa.Column("os", sa.String(length=32), nullable=False),
        sa.Column("source", sa.String(length=64), nullable=True),
        sa.ForeignKeyConstraint(
            ["link_id"], ["links.id"], name="fk_clicks_link_id_links", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("clicks") as batch:
        batch.create_index("ix_clicks_link_id", ["link_id"], unique=False)
        batch.create_index("ix_clicks_ts", ["ts"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("clicks") as batch:
        batch.drop_index("ix_clicks_ts")
        batch.drop_index("ix_clicks_link_id")
    op.drop_table("clicks")
