"""Read/write services for members, prioritized worklist, contact outcomes, and admin status."""

from __future__ import annotations

import logging
import math
import uuid
from datetime import datetime, timezone

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.eligibility import evaluate_contact_eligibility
from app.models import ContactOutcome, Member
from app.repositories.store import (
    AuditRepository,
    ClaimRepository,
    IngestRunRepository,
    MemberRepository,
    OutcomeRepository,
)
from app.schemas import (
    AdminStatusResponse,
    ClaimSummary,
    ContactOutcomeCreate,
    ContactOutcomeResponse,
    MemberDetailResponse,
    MemberListResponse,
    MemberSummaryResponse,
    WorklistItemResponse,
    WorklistResponse,
)

logger = logging.getLogger(__name__)


def _to_member_summary(member: Member) -> MemberSummaryResponse:
    eligibility = evaluate_contact_eligibility(
        deceased_date=member.deceased_date,
        contact_prefs_raw=member.contact_prefs_raw,
    )
    gap_codes = sorted(g.measure_code for g in member.gaps)
    latest_outcome = member.outcomes[0].outcome if member.outcomes else None
    return MemberSummaryResponse(
        tenant_id=member.tenant_id,
        member_id=member.member_id,
        care_manager=member.care_manager,
        risk_score=float(member.risk_score),
        open_gaps=gap_codes,
        open_gap_count=member.open_gap_count,
        preferred_language=member.preferred_language,
        phone_valid=member.phone_valid,
        phone_issue=member.phone_issue,
        is_callable=eligibility.is_callable,
        ineligibility_reasons=list(eligibility.reasons),
        last_contact_at_utc=member.last_contact_at_utc,
        last_contact_outcome=member.last_contact_outcome,
        latest_recorded_outcome=latest_outcome,
        data_quality_flags=list(member.data_quality_flags or []),
    )


def list_members_service(
    *,
    session: Session,
    tenant_id: str,
    page: int,
    page_size: int,
    care_manager: str | None = None,
    search: str | None = None,
) -> MemberListResponse:
    repo = MemberRepository(session)
    rows, total = repo.list_members(
        tenant_id=tenant_id,
        page=page,
        page_size=page_size,
        care_manager=care_manager,
        search=search,
    )
    total_pages = math.ceil(total / page_size) if total > 0 else 0
    return MemberListResponse(
        tenant_id=tenant_id,
        page=page,
        page_size=page_size,
        total=total,
        total_pages=total_pages,
        care_manager_filter=care_manager,
        search=search,
        items=[_to_member_summary(m) for m in rows],
    )


def get_member_detail_service(
    *,
    session: Session,
    tenant_id: str,
    member_id: str,
) -> MemberDetailResponse:
    member_repo = MemberRepository(session)
    claim_repo = ClaimRepository(session)
    member = member_repo.get_by_member_id(tenant_id, member_id, include_relations=True)
    if member is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Member '{member_id}' not found for tenant '{tenant_id}'.",
        )
    summary = _to_member_summary(member)
    claims = claim_repo.list_for_member(tenant_id, member_id)
    return MemberDetailResponse(
        **summary.model_dump(),
        first_name=member.first_name,
        last_name=member.last_name,
        sex=member.sex,
        birth_year=member.birth_year,
        phone_raw=member.phone_raw,
        last_contact_at_raw=member.last_contact_at_raw,
        timestamp_after_snapshot=member.timestamp_after_snapshot,
        contact_prefs_raw=member.contact_prefs_raw,
        consent_phone=member.consent_phone,
        consent_sms=member.consent_sms,
        do_not_contact=member.do_not_contact,
        deceased_date=member.deceased_date,
        source_snapshot_date=member.source_snapshot_date,
        source_page=member.source_page,
        claims=[
            ClaimSummary(
                code=c.code,
                service_date=c.service_date,
                received_date=c.received_date,
                note=c.note,
            )
            for c in claims
        ],
        contact_outcomes=[ContactOutcomeResponse.model_validate(o) for o in member.outcomes],
        created_at=member.created_at,
        updated_at=member.updated_at,
    )


def get_worklist_service(
    *,
    session: Session,
    tenant_id: str,
    care_manager: str,
    callable_only: bool = False,
) -> WorklistResponse:
    repo = MemberRepository(session)
    members = repo.get_worklist(tenant_id=tenant_id, care_manager=care_manager)

    items: list[WorklistItemResponse] = []
    callable_count = 0
    non_callable_count = 0

    for rank, member in enumerate(members, start=1):
        eligibility = evaluate_contact_eligibility(
            deceased_date=member.deceased_date,
            contact_prefs_raw=member.contact_prefs_raw,
        )
        if eligibility.is_callable:
            callable_count += 1
        else:
            non_callable_count += 1

        if callable_only and not eligibility.is_callable:
            continue

        latest_outcome = member.outcomes[0].outcome if member.outcomes else None
        items.append(
            WorklistItemResponse(
                priority_rank=rank,
                member_id=member.member_id,
                care_manager=member.care_manager,
                risk_score=float(member.risk_score),
                open_gaps=sorted(g.measure_code for g in member.gaps),
                open_gap_count=member.open_gap_count,
                is_callable=eligibility.is_callable,
                ineligibility_reasons=list(eligibility.reasons),
                phone_valid=member.phone_valid,
                phone_issue=member.phone_issue,
                preferred_language=member.preferred_language,
                last_contact_at_utc=member.last_contact_at_utc,
                last_contact_outcome=member.last_contact_outcome,
                latest_recorded_outcome=latest_outcome,
            )
        )

    return WorklistResponse(
        tenant_id=tenant_id,
        care_manager=care_manager,
        total_members=len(members),
        callable_count=callable_count,
        non_callable_count=non_callable_count,
        items=items,
    )


def record_contact_outcome_service(
    *,
    session: Session,
    tenant_id: str,
    member_id: str,
    payload: ContactOutcomeCreate,
    actor: str | None = None,
) -> ContactOutcomeResponse:
    member_repo = MemberRepository(session)
    outcome_repo = OutcomeRepository(session)
    audit_repo = AuditRepository(session)

    member = member_repo.get_by_member_id(tenant_id, member_id)
    if member is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Member '{member_id}' not found for tenant '{tenant_id}'.",
        )

    eligibility = evaluate_contact_eligibility(
        deceased_date=member.deceased_date,
        contact_prefs_raw=member.contact_prefs_raw,
    )
    if not eligibility.is_callable:
        audit_repo.record(
            event_id=str(uuid.uuid4()),
            tenant_id=tenant_id,
            event_type="outcome.blocked",
            entity_type="member",
            entity_id=member_id,
            actor=actor or payload.recorded_by,
            details={"reasons": list(eligibility.reasons), "attempted_outcome": payload.outcome},
        )
        session.commit()
        logger.warning(
            "Blocked outreach attempt for non-callable member",
            extra={
                "safe_fields": {
                    "tenant_id": tenant_id,
                    "member_id": member_id,
                    "reasons": list(eligibility.reasons),
                }
            },
        )
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={
                "message": "Member is not eligible for outreach contact.",
                "reasons": list(eligibility.reasons),
            },
        )

    now = datetime.now(timezone.utc)
    contacted_at = payload.contacted_at or now
    if contacted_at.tzinfo is None:
        contacted_at = contacted_at.replace(tzinfo=timezone.utc)
    else:
        contacted_at = contacted_at.astimezone(timezone.utc)

    outcome = ContactOutcome(
        outcome_id=str(uuid.uuid4()),
        tenant_id=tenant_id,
        member_id=member_id,
        outcome=payload.outcome,
        notes=payload.notes,
        recorded_by=payload.recorded_by or actor,
        contacted_at=contacted_at,
        created_at=now,
    )
    outcome_repo.add_outcome(outcome)
    audit_repo.record(
        event_id=str(uuid.uuid4()),
        tenant_id=tenant_id,
        event_type="outcome.recorded",
        entity_type="contact_outcome",
        entity_id=outcome.outcome_id,
        actor=payload.recorded_by or actor,
        details={"member_id": member_id, "outcome": payload.outcome},
    )
    session.commit()

    logger.info(
        "Recorded contact outcome",
        extra={
            "safe_fields": {
                "tenant_id": tenant_id,
                "member_id": member_id,
                "outcome_id": outcome.outcome_id,
                "outcome": payload.outcome,
            }
        },
    )
    return ContactOutcomeResponse.model_validate(outcome)


def get_admin_status_service(*, session: Session, tenant_id: str) -> AdminStatusResponse:
    member_repo = MemberRepository(session)
    claim_repo = ClaimRepository(session)
    outcome_repo = OutcomeRepository(session)
    run_repo = IngestRunRepository(session)

    latest_run = run_repo.get_latest(tenant_id)
    last_ok = run_repo.get_last_successful(tenant_id)

    return AdminStatusResponse(
        tenant_id=tenant_id,
        latest_run_id=latest_run.run_id if latest_run else None,
        ingestion_status=latest_run.status if latest_run else "never_run",
        total_members=member_repo.count_members(tenant_id),
        total_claims=claim_repo.count_claims(tenant_id),
        total_outcomes=outcome_repo.count_outcomes(tenant_id),
        inserted_count=latest_run.inserted_count if latest_run else 0,
        updated_count=latest_run.updated_count if latest_run else 0,
        unchanged_count=latest_run.unchanged_count if latest_run else 0,
        rejected_count=latest_run.rejected_count if latest_run else 0,
        duplicate_count=latest_run.duplicate_count if latest_run else 0,
        warning_count=latest_run.warning_count if latest_run else 0,
        last_successful_ingestion_at=last_ok.completed_at if last_ok else None,
        snapshot_date=latest_run.snapshot_date if latest_run else None,
    )
