"""Add Atlasyn v2 support: field timestamps, sticky consent tracking, and delivery deduplication.

Revision ID: 0002_atlasyn_v2_support
Revises: 0001_initial_schema
Create Date: 2026-12-31
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_atlasyn_v2_support"
down_revision: str | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("members", sa.Column("consent_outreach", sa.String(length=32), nullable=True))
    op.add_column(
        "members",
        sa.Column("consent_opt_out_sticky", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.add_column("members", sa.Column("consent_cleared_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("members", sa.Column("consent_cleared_by", sa.String(length=128), nullable=True))
    op.add_column("members", sa.Column("feed_version", sa.String(length=16), nullable=True, server_default="1"))
    op.add_column("members", sa.Column("source_updated_at_utc", sa.DateTime(timezone=True), nullable=True))
    op.add_column("members", sa.Column("field_timestamps", sa.JSON(), nullable=True))

    # Backfill sticky opt-out flag for any existing v1 rows already marked opted-out or phone=false.
    op.execute(
        sa.text(
            "UPDATE members SET consent_opt_out_sticky = true, consent_outreach = 'revoked' "
            "WHERE do_not_contact = true OR consent_phone = false"
        )
    )

    op.add_column("ingest_runs", sa.Column("feed_version", sa.String(length=16), nullable=True, server_default="1"))
    op.add_column("ingest_runs", sa.Column("delivery_id", sa.String(length=128), nullable=True))

    op.create_table(
        "ingest_deliveries",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("delivery_id", sa.String(length=128), nullable=False),
        sa.Column("feed_version", sa.String(length=16), nullable=False),
        sa.Column("payload_hash", sa.String(length=64), nullable=False),
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.tenant_id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "delivery_id", name="uq_ingest_deliveries_tenant_delivery"),
    )
    op.create_index(
        "ix_ingest_deliveries_tenant_received", "ingest_deliveries", ["tenant_id", "received_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_ingest_deliveries_tenant_received", table_name="ingest_deliveries")
    op.drop_table("ingest_deliveries")
    op.drop_column("ingest_runs", "delivery_id")
    op.drop_column("ingest_runs", "feed_version")
    op.drop_column("members", "field_timestamps")
    op.drop_column("members", "source_updated_at_utc")
    op.drop_column("members", "feed_version")
    op.drop_column("members", "consent_cleared_by")
    op.drop_column("members", "consent_cleared_at")
    op.drop_column("members", "consent_opt_out_sticky")
    op.drop_column("members", "consent_outreach")
