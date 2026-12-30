"""Initial tenant-scoped schema for Cobalt Springs ingestion service.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-30
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001_initial_schema"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "tenants",
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("display_name", sa.String(length=255), nullable=False),
        sa.Column("api_version", sa.String(length=32), nullable=True),
        sa.Column("snapshot_date", sa.Date(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id"),
    )

    op.create_table(
        "members",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("member_id", sa.String(length=64), nullable=False),
        sa.Column("first_name", sa.String(length=128), nullable=False),
        sa.Column("last_name", sa.String(length=128), nullable=False),
        sa.Column("sex", sa.String(length=16), nullable=True),
        sa.Column("birth_year", sa.Integer(), nullable=True),
        sa.Column("preferred_language", sa.String(length=16), nullable=True),
        sa.Column("phone_raw", sa.String(length=64), nullable=True),
        sa.Column("phone_valid", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("phone_issue", sa.String(length=64), nullable=True),
        sa.Column("care_manager", sa.String(length=128), nullable=False),
        sa.Column("risk_score", sa.Numeric(precision=10, scale=4), nullable=False),
        sa.Column("open_gap_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("last_contact_at_raw", sa.String(length=64), nullable=True),
        sa.Column("last_contact_at_utc", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_contact_outcome", sa.String(length=64), nullable=True),
        sa.Column("timestamp_after_snapshot", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("contact_prefs_raw", sa.JSON(), nullable=True),
        sa.Column("consent_phone", sa.Boolean(), nullable=True),
        sa.Column("consent_sms", sa.Boolean(), nullable=True),
        sa.Column("do_not_contact", sa.Boolean(), nullable=True),
        sa.Column("deceased_date", sa.Date(), nullable=True),
        sa.Column("source_snapshot_date", sa.Date(), nullable=True),
        sa.Column("source_page", sa.Integer(), nullable=True),
        sa.Column("payload_hash", sa.String(length=64), nullable=False),
        sa.Column("data_quality_flags", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.tenant_id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "member_id", name="uq_members_tenant_member"),
    )
    op.create_index("ix_members_tenant_care_manager", "members", ["tenant_id", "care_manager"])
    op.create_index(
        "ix_members_tenant_worklist",
        "members",
        ["tenant_id", "care_manager", "open_gap_count", "risk_score", "member_id"],
    )
    op.create_index("ix_members_tenant_member_id", "members", ["tenant_id", "member_id"])

    op.create_table(
        "member_gaps",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("member_id", sa.String(length=64), nullable=False),
        sa.Column("measure_code", sa.String(length=32), nullable=False),
        sa.Column("snapshot_date", sa.Date(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="open"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "member_id"],
            ["members.tenant_id", "members.member_id"],
            name="fk_member_gaps_member",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id", "member_id", "measure_code", name="uq_member_gaps_tenant_member_code"
        ),
    )
    op.create_index("ix_member_gaps_tenant_measure", "member_gaps", ["tenant_id", "measure_code"])

    op.create_table(
        "claims",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("member_id", sa.String(length=64), nullable=False),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("service_date", sa.Date(), nullable=False),
        sa.Column("received_date", sa.Date(), nullable=False),
        sa.Column("note", sa.String(length=255), nullable=True),
        sa.Column("payload_hash", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.tenant_id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id",
            "member_id",
            "code",
            "service_date",
            "received_date",
            name="uq_claims_natural_key",
        ),
    )
    op.create_index("ix_claims_tenant_member", "claims", ["tenant_id", "member_id"])

    op.create_table(
        "ingest_runs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("snapshot_date", sa.Date(), nullable=True),
        sa.Column("source_path", sa.String(length=512), nullable=True),
        sa.Column("total_member_records", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("total_claim_records", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("inserted_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("updated_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("unchanged_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("rejected_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("duplicate_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("claims_inserted_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("claims_updated_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("claims_unchanged_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("claims_rejected_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("warning_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("validation_summary", sa.JSON(), nullable=True),
        sa.Column("error_summary", sa.String(length=1000), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.tenant_id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id"),
    )
    op.create_index("ix_ingest_runs_tenant_started", "ingest_runs", ["tenant_id", "started_at"])

    op.create_table(
        "contact_outcomes",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("outcome_id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("member_id", sa.String(length=64), nullable=False),
        sa.Column("outcome", sa.String(length=32), nullable=False),
        sa.Column("notes", sa.String(length=500), nullable=True),
        sa.Column("recorded_by", sa.String(length=128), nullable=True),
        sa.Column("contacted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "member_id"],
            ["members.tenant_id", "members.member_id"],
            name="fk_contact_outcomes_member",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("outcome_id"),
    )
    op.create_index(
        "ix_outcomes_tenant_member_ts", "contact_outcomes", ["tenant_id", "member_id", "contacted_at"]
    )

    op.create_table(
        "audit_events",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("event_id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("entity_type", sa.String(length=64), nullable=True),
        sa.Column("entity_id", sa.String(length=128), nullable=True),
        sa.Column("actor", sa.String(length=128), nullable=True),
        sa.Column("details", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("event_id"),
    )
    op.create_index("ix_audit_events_tenant_created", "audit_events", ["tenant_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_audit_events_tenant_created", table_name="audit_events")
    op.drop_table("audit_events")
    op.drop_index("ix_outcomes_tenant_member_ts", table_name="contact_outcomes")
    op.drop_table("contact_outcomes")
    op.drop_index("ix_ingest_runs_tenant_started", table_name="ingest_runs")
    op.drop_table("ingest_runs")
    op.drop_index("ix_claims_tenant_member", table_name="claims")
    op.drop_table("claims")
    op.drop_index("ix_member_gaps_tenant_measure", table_name="member_gaps")
    op.drop_table("member_gaps")
    op.drop_index("ix_members_tenant_member_id", table_name="members")
    op.drop_index("ix_members_tenant_worklist", table_name="members")
    op.drop_index("ix_members_tenant_care_manager", table_name="members")
    op.drop_table("members")
    op.drop_table("tenants")
