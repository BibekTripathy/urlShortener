"""domains table, links.domain_id, uniqueness (domain_id, code)

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-02

The primary host is seeded from BASE_URL as read by the app Settings *at migration time*
(falling back to "localhost"). It is the row with owner_id NULL. The app reconciles that row
with the current BASE_URL on every startup (service.ensure_primary_domain), so a BASE_URL that
differs between migrating and running, or changes later, is corrected automatically.

Downgrade refuses to run while links on custom domains exist: dropping domain_id would make
their codes collide with (or silently move onto) the primary host. Delete those links (or the
domains, with ?delete_links=true) first.
"""

from collections.abc import Sequence
from datetime import UTC, datetime
from urllib.parse import urlsplit

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FK_LINKS_DOMAIN = "fk_links_domain_id_domains"
FK_DOMAINS_OWNER = "fk_domains_owner_id_users"
UQ_DOMAIN_CODE = "uq_links_domain_id_code"
FALLBACK_HOST = "localhost"


def seed_host() -> str:
    try:
        from app.config import get_settings

        return (urlsplit(get_settings().base_url).hostname or FALLBACK_HOST).lower()
    except Exception:  # noqa: BLE001 - settings unusable here: startup reconciles the row
        return FALLBACK_HOST


def upgrade() -> None:
    domains = op.create_table(
        "domains",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("hostname", sa.String(length=253), nullable=False),
        sa.Column("owner_id", sa.Integer(), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verification_token", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], name=FK_DOMAINS_OWNER),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_domains_hostname", "domains", ["hostname"], unique=True)
    op.create_index("ix_domains_owner_id", "domains", ["owner_id"], unique=False)

    now = datetime.now(UTC)
    op.bulk_insert(domains, [{
        "hostname": seed_host(), "owner_id": None, "verified_at": now,
        "verification_token": None, "created_at": now,
    }])

    with op.batch_alter_table("links") as batch:
        batch.add_column(sa.Column("domain_id", sa.Integer(), nullable=True))
    # Every existing link lives on the primary host.
    op.execute(
        "UPDATE links SET domain_id = "
        "(SELECT id FROM domains WHERE owner_id IS NULL ORDER BY id LIMIT 1)"
    )
    with op.batch_alter_table("links") as batch:
        batch.alter_column("domain_id", existing_type=sa.Integer(), nullable=False)
        batch.create_foreign_key(FK_LINKS_DOMAIN, "domains", ["domain_id"], ["id"])
        batch.drop_index("ix_links_code")
        batch.create_index("ix_links_code", ["code"], unique=False)
        batch.create_unique_constraint(UQ_DOMAIN_CODE, ["domain_id", "code"])


def downgrade() -> None:
    bind = op.get_bind()
    custom = bind.execute(sa.text(
        "SELECT count(*) FROM links JOIN domains ON domains.id = links.domain_id "
        "WHERE domains.owner_id IS NOT NULL"
    )).scalar()
    if custom:
        raise RuntimeError(
            f"{custom} link(s) live on custom domains; delete them before downgrading "
            "below 0005 (their codes are only unique per domain)"
        )
    with op.batch_alter_table("links") as batch:
        batch.drop_constraint(UQ_DOMAIN_CODE, type_="unique")
        batch.drop_constraint(FK_LINKS_DOMAIN, type_="foreignkey")
        batch.drop_index("ix_links_code")
        batch.create_index("ix_links_code", ["code"], unique=True)
        batch.drop_column("domain_id")
    op.drop_index("ix_domains_owner_id", table_name="domains")
    op.drop_index("ix_domains_hostname", table_name="domains")
    op.drop_table("domains")
