"""Pydantic v2 API contracts for ingestion, members, worklist, outcomes, and status."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

AllowedOutcome = Literal["reached", "voicemail", "no_answer", "wrong_number"]


class HealthResponse(BaseModel):
    status: str = "ok"
    service: str
    environment: str


class ReadinessResponse(BaseModel):
    status: Literal["ready", "not_ready"]
    database: Literal["connected", "disconnected"]
    detail: str | None = None


class IngestRequest(BaseModel):
    data_dir: str | None = Field(
        default=None,
        description="Optional override path to directory containing the 7 JSON export files.",
    )


class IngestRunResponse(BaseModel):
    run_id: str
    tenant_id: str
    status: str
    snapshot_date: date | None = None
    total_member_records: int
    total_claim_records: int
    inserted_count: int
    updated_count: int
    unchanged_count: int
    rejected_count: int
    duplicate_count: int
    claims_inserted_count: int
    claims_updated_count: int
    claims_unchanged_count: int
    claims_rejected_count: int
    warning_count: int
    validation_summary: dict[str, Any] | None = None
    error_summary: str | None = None
    started_at: datetime
    completed_at: datetime | None = None


class ClaimSummary(BaseModel):
    code: str
    service_date: date
    received_date: date
    note: str | None = None


class ContactOutcomeCreate(BaseModel):
    outcome: AllowedOutcome
    contacted_at: datetime | None = Field(
        default=None,
        description="Optional ISO-8601 timestamp; defaults to current UTC time.",
    )
    notes: str | None = Field(default=None, max_length=500)
    recorded_by: str | None = Field(default=None, max_length=128)


class ContactOutcomeResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    outcome_id: str
    tenant_id: str
    member_id: str
    outcome: str
    notes: str | None = None
    recorded_by: str | None = None
    contacted_at: datetime
    created_at: datetime


class MemberSummaryResponse(BaseModel):
    tenant_id: str
    member_id: str
    care_manager: str
    risk_score: float
    open_gaps: list[str]
    open_gap_count: int
    preferred_language: str | None = None
    phone_valid: bool
    phone_issue: str | None = None
    is_callable: bool
    ineligibility_reasons: list[str]
    last_contact_at_utc: datetime | None = None
    last_contact_outcome: str | None = None
    latest_recorded_outcome: str | None = None
    data_quality_flags: list[str]


class MemberDetailResponse(MemberSummaryResponse):
    first_name: str
    last_name: str
    sex: str | None = None
    birth_year: int | None = None
    phone_raw: str | None = None
    last_contact_at_raw: str | None = None
    timestamp_after_snapshot: bool
    contact_prefs_raw: dict[str, Any] | None = None
    consent_phone: bool | None = None
    consent_sms: bool | None = None
    do_not_contact: bool | None = None
    deceased_date: date | None = None
    source_snapshot_date: date | None = None
    source_page: int | None = None
    claims: list[ClaimSummary] = Field(default_factory=list)
    contact_outcomes: list[ContactOutcomeResponse] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class MemberListResponse(BaseModel):
    tenant_id: str
    page: int
    page_size: int
    total: int
    total_pages: int
    care_manager_filter: str | None = None
    search: str | None = None
    items: list[MemberSummaryResponse]


class WorklistItemResponse(BaseModel):
    priority_rank: int
    member_id: str
    care_manager: str
    risk_score: float
    open_gaps: list[str]
    open_gap_count: int
    is_callable: bool
    ineligibility_reasons: list[str]
    phone_valid: bool
    phone_issue: str | None = None
    preferred_language: str | None = None
    last_contact_at_utc: datetime | None = None
    last_contact_outcome: str | None = None
    latest_recorded_outcome: str | None = None


class WorklistResponse(BaseModel):
    tenant_id: str
    care_manager: str
    ranking_rule: str = "open_gap_count DESC, risk_score DESC, member_id ASC (no preference between CBP and GSD)"
    total_members: int
    callable_count: int
    non_callable_count: int
    items: list[WorklistItemResponse]


class AdminStatusResponse(BaseModel):
    tenant_id: str
    latest_run_id: str | None = None
    ingestion_status: str
    total_members: int
    total_claims: int
    total_outcomes: int
    inserted_count: int
    updated_count: int
    unchanged_count: int
    rejected_count: int
    duplicate_count: int
    warning_count: int
    last_successful_ingestion_at: datetime | None = None
    snapshot_date: date | None = None
