"""users table and links.owner_id

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FK_NAME = "fk_links_owner_id_users"


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_users_email", "users", ["email"], unique=True)
    # batch: SQLite can't ALTER TABLE ADD CONSTRAINT, so it recreates the table there.
    with op.batch_alter_table("links") as batch:
        batch.add_column(sa.Column("owner_id", sa.Integer(), nullable=True))
        batch.create_index("ix_links_owner_id", ["owner_id"], unique=False)
        batch.create_foreign_key(FK_NAME, "users", ["owner_id"], ["id"])


def downgrade() -> None:
    with op.batch_alter_table("links") as batch:
        batch.drop_constraint(FK_NAME, type_="foreignkey")
        batch.drop_index("ix_links_owner_id")
        batch.drop_column("owner_id")
    op.drop_index("ix_users_email", table_name="users")
    op.drop_table("users")
