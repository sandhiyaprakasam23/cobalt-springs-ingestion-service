"""Tenant-scoped SQLAlchemy 2.x database models."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Tenant(Base):
    __tablename__ = "tenants"

    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    api_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    snapshot_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )


class Member(Base):
    __tablename__ = "members"
    __table_args__ = (
        UniqueConstraint("tenant_id", "member_id", name="uq_members_tenant_member"),
        Index("ix_members_tenant_care_manager", "tenant_id", "care_manager"),
        Index(
            "ix_members_tenant_worklist",
            "tenant_id",
            "care_manager",
            "open_gap_count",
            "risk_score",
            "member_id",
        ),
        Index("ix_members_tenant_member_id", "tenant_id", "member_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tenants.tenant_id", ondelete="RESTRICT"), nullable=False
    )
    member_id: Mapped[str] = mapped_column(String(64), nullable=False)

    first_name: Mapped[str] = mapped_column(String(128), nullable=False)
    last_name: Mapped[str] = mapped_column(String(128), nullable=False)
    sex: Mapped[str | None] = mapped_column(String(16), nullable=True)
    birth_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    preferred_language: Mapped[str | None] = mapped_column(String(16), nullable=True)

    # Preserve verbatim source phone without silent repair
    phone_raw: Mapped[str | None] = mapped_column(String(64), nullable=True)
    phone_valid: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    phone_issue: Mapped[str | None] = mapped_column(String(64), nullable=True)

    care_manager: Mapped[str] = mapped_column(String(128), nullable=False)
    risk_score: Mapped[Decimal] = mapped_column(Numeric(10, 4), nullable=False)
    open_gap_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    last_contact_at_raw: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_contact_at_utc: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_contact_outcome: Mapped[str | None] = mapped_column(String(64), nullable=True)
    timestamp_after_snapshot: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    # Preserve raw consent payload; nullable so missing/malformed consent fails closed
    contact_prefs_raw: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    consent_phone: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    consent_sms: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    do_not_contact: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    consent_outreach: Mapped[str | None] = mapped_column(String(32), nullable=True)
    consent_opt_out_sticky: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    consent_cleared_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    consent_cleared_by: Mapped[str | None] = mapped_column(String(128), nullable=True)

    deceased_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    source_snapshot_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    source_page: Mapped[int | None] = mapped_column(Integer, nullable=True)
    feed_version: Mapped[str | None] = mapped_column(String(16), nullable=True, default="1")
    source_updated_at_utc: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    field_timestamps: Mapped[dict[str, str] | None] = mapped_column(JSON, nullable=True)

    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    data_quality_flags: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)

    gaps: Mapped[list[MemberGap]] = relationship(
        "MemberGap",
        back_populates="member",
        cascade="all, delete-orphan",
        order_by="MemberGap.measure_code",
    )
    outcomes: Mapped[list[ContactOutcome]] = relationship(
        "ContactOutcome",
        back_populates="member",
        order_by="desc(ContactOutcome.contacted_at), desc(ContactOutcome.id)",
    )


class MemberGap(Base):
    __tablename__ = "member_gaps"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "member_id"],
            ["members.tenant_id", "members.member_id"],
            ondelete="CASCADE",
            name="fk_member_gaps_member",
        ),
        UniqueConstraint(
            "tenant_id", "member_id", "measure_code", name="uq_member_gaps_tenant_member_code"
        ),
        Index("ix_member_gaps_tenant_measure", "tenant_id", "measure_code"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    member_id: Mapped[str] = mapped_column(String(64), nullable=False)
    measure_code: Mapped[str] = mapped_column(String(32), nullable=False)
    snapshot_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="open")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)

    member: Mapped[Member] = relationship("Member", back_populates="gaps")


class Claim(Base):
    __tablename__ = "claims"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "member_id",
            "code",
            "service_date",
            "received_date",
            name="uq_claims_natural_key",
        ),
        Index("ix_claims_tenant_member", "tenant_id", "member_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tenants.tenant_id", ondelete="RESTRICT"), nullable=False
    )
    member_id: Mapped[str] = mapped_column(String(64), nullable=False)
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    service_date: Mapped[date] = mapped_column(Date, nullable=False)
    received_date: Mapped[date] = mapped_column(Date, nullable=False)
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class IngestRun(Base):
    __tablename__ = "ingest_runs"
    __table_args__ = (
        Index("ix_ingest_runs_tenant_started", "tenant_id", "started_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    tenant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tenants.tenant_id", ondelete="RESTRICT"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    feed_version: Mapped[str | None] = mapped_column(String(16), nullable=True, default="1")
    delivery_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    snapshot_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    source_path: Mapped[str | None] = mapped_column(String(512), nullable=True)

    total_member_records: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_claim_records: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    inserted_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    unchanged_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rejected_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    duplicate_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    claims_inserted_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    claims_updated_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    claims_unchanged_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    claims_rejected_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    warning_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    validation_summary: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    error_summary: Mapped[str | None] = mapped_column(String(1000), nullable=True)

    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ContactOutcome(Base):
    __tablename__ = "contact_outcomes"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "member_id"],
            ["members.tenant_id", "members.member_id"],
            ondelete="RESTRICT",
            name="fk_contact_outcomes_member",
        ),
        Index("ix_outcomes_tenant_member_ts", "tenant_id", "member_id", "contacted_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    outcome_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    member_id: Mapped[str] = mapped_column(String(64), nullable=False)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    notes: Mapped[str | None] = mapped_column(String(500), nullable=True)
    recorded_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    contacted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)

    member: Mapped[Member] = relationship("Member", back_populates="outcomes")


class IngestDelivery(Base):
    """Tracks processed feed deliveries per tenant for retry-safe v2 idempotency."""

    __tablename__ = "ingest_deliveries"
    __table_args__ = (
        UniqueConstraint("tenant_id", "delivery_id", name="uq_ingest_deliveries_tenant_delivery"),
        Index("ix_ingest_deliveries_tenant_received", "tenant_id", "received_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tenants.tenant_id", ondelete="RESTRICT"), nullable=False
    )
    delivery_id: Mapped[str] = mapped_column(String(128), nullable=False)
    feed_version: Mapped[str] = mapped_column(String(16), nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    run_id: Mapped[str] = mapped_column(String(64), nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (
        Index("ix_audit_events_tenant_created", "tenant_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    entity_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    actor: Mapped[str | None] = mapped_column(String(128), nullable=True)
    details: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
