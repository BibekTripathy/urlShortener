"""accounts, API keys, abuse reports, moderation

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-08

PRODUCTION SAFETY. Like 0006, this runs at build time while the previous release (M7) is
still serving traffic from the same database, so it is strictly additive:
- new tables (`api_keys`, `user_tokens`, `recovery_codes`, `reports`) that M7 never reads;
- new `users` / `links` columns that are nullable, or NOT NULL with a server default
  (`users.is_admin`), so M7's INSERTs (which name none of them) still succeed.
Nothing is dropped or renamed. M7 ignores every new column, so rolling the *code* back to M7
is safe; downgrading the *schema* is for development only.

The ALTERs need a brief ACCESS EXCLUSIVE lock on the hot `users` and `links` tables, so on
PostgreSQL the wait is capped (see 0006 for the reasoning): a long transaction makes the
build fail fast and retry instead of queueing every request behind the ALTER.

Backfill: every existing user gets `email_verified_at = created_at`. They registered before
verification existed, and locking them out of link creation the day verification is switched
on would be a regression. It is one UPDATE inside the migration transaction; on a very large
`users` table it would have to be batched. Users inserted by M7 code between this migration
and the M8 release keep NULL, which means "unverified" (README "M8 rollout notes").

Every new table is guarded with `has_table`: a dev database started once with the M8 app has
the tables already (create_all adds missing tables, never missing columns).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

USER_COLUMNS = (
    "email_verified_at", "password_changed_at", "is_admin",
    "totp_secret_enc", "totp_enabled_at", "totp_last_step",
)
LINK_COLUMNS = ("disabled_at", "disabled_reason")
NEW_TABLES = ("reports", "recovery_codes", "user_tokens", "api_keys")  # drop order


def _create_api_keys() -> None:
    op.create_table(
        "api_keys",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("prefix", sa.String(length=16), nullable=False),
        sa.Column("key_hash", sa.String(length=64), nullable=False),
        sa.Column("scopes", sa.String(length=255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_api_keys_user_id", "api_keys", ["user_id"])
    op.create_index("ix_api_keys_key_hash", "api_keys", ["key_hash"], unique=True)


def _create_user_tokens() -> None:
    op.create_table(
        "user_tokens",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_user_tokens_user_id", "user_tokens", ["user_id"])
    op.create_index("ix_user_tokens_token_hash", "user_tokens", ["token_hash"], unique=True)


def _create_recovery_codes() -> None:
    op.create_table(
        "recovery_codes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("code_hash", sa.String(length=64), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_recovery_codes_user_id", "recovery_codes", ["user_id"])


def _create_reports() -> None:
    op.create_table(
        "reports",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("link_id", sa.Integer(), nullable=True),
        sa.Column("host", sa.String(length=253), nullable=False),
        sa.Column("code", sa.String(length=32), nullable=False),
        sa.Column("category", sa.String(length=16), nullable=False),
        sa.Column("details", sa.String(length=1000), nullable=False, server_default=""),
        sa.Column("reporter_email", sa.String(length=320), nullable=True),
        sa.Column("ip_hash", sa.String(length=64), nullable=False),
        sa.Column("report_day", sa.Date(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="open"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_by", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(["link_id"], ["links.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["resolved_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("host", "code", "ip_hash", "report_day", name="uq_reports_dedupe"),
    )
    op.create_index("ix_reports_link_id", "reports", ["link_id"])
    op.create_index("ix_reports_status_created", "reports", ["status", "created_at"])


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        # SET LOCAL: only for this migration transaction (env.py runs one transaction).
        op.execute("SET LOCAL lock_timeout = '3s'")

    with op.batch_alter_table("users") as batch:
        batch.add_column(sa.Column("email_verified_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(
            sa.Column("password_changed_at", sa.DateTime(timezone=True), nullable=True)
        )
        # server_default: existing rows are not admins and M7's INSERTs still work.
        batch.add_column(
            sa.Column("is_admin", sa.Boolean(), nullable=False, server_default=sa.false())
        )
        batch.add_column(sa.Column("totp_secret_enc", sa.String(length=255), nullable=True))
        batch.add_column(sa.Column("totp_enabled_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("totp_last_step", sa.BigInteger(), nullable=True))
    # Everyone who exists now registered before verification did: count them as verified.
    op.execute("UPDATE users SET email_verified_at = created_at WHERE email_verified_at IS NULL")

    with op.batch_alter_table("links") as batch:
        batch.add_column(sa.Column("disabled_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("disabled_reason", sa.String(length=255), nullable=True))

    inspector = sa.inspect(bind)
    for table, create in (
        ("api_keys", _create_api_keys),
        ("user_tokens", _create_user_tokens),
        ("recovery_codes", _create_recovery_codes),
        ("reports", _create_reports),
    ):
        if not inspector.has_table(table):
            create()


def downgrade() -> None:
    # Development only: this drops API keys, reports, 2FA secrets and moderation state.
    # Production never downgrades (additive-only policy); it rolls the code back instead.
    for table in NEW_TABLES:
        op.drop_table(table)  # indexes and constraints go with the table
    with op.batch_alter_table("links") as batch:
        for name in reversed(LINK_COLUMNS):
            batch.drop_column(name)
    with op.batch_alter_table("users") as batch:
        for name in reversed(USER_COLUMNS):
            batch.drop_column(name)
