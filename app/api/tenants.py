"""Tenant-scoped ingestion, member, worklist, and contact outcome endpoints."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import unquote

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.core.security import AuthenticatedPrincipal, require_tenant_access
from app.database import get_db
from app.schemas import (
    ConsentClearanceRequest,
    ConsentClearanceResponse,
    ContactOutcomeCreate,
    ContactOutcomeResponse,
    IngestRequest,
    IngestRunResponse,
    IngestV2Request,
    MemberDetailResponse,
    MemberListResponse,
    WorklistResponse,
)
from app.services.ingestion import run_ingestion, run_ingestion_v2
from app.services.queries import (
    clear_consent_opt_out_service,
    get_member_detail_service,
    get_worklist_service,
    list_members_service,
    record_contact_outcome_service,
)

router = APIRouter(prefix="/api/v1/tenants/{tenant_id}", tags=["tenants"])


@router.post(
    "/ingest",
    response_model=IngestRunResponse,
    status_code=status.HTTP_200_OK,
    summary="Run idempotent ingestion for tenant",
)
def ingest_tenant_data(
    tenant_id: str,
    payload: IngestRequest | None = None,
    _principal: AuthenticatedPrincipal = Depends(require_tenant_access),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> IngestRunResponse:
    if payload and payload.data_dir:
        if not settings.allow_ingest_data_dir_override:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Custom data_dir overrides are disabled in this environment.",
            )
        data_dir = Path(payload.data_dir)
    else:
        data_dir = settings.resolve_data_dir()
    try:
        ingest_run = run_ingestion(
            session=db,
            tenant_id=tenant_id,
            data_dir=data_dir,
            actor="api_ingest",
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc

    return IngestRunResponse(
        run_id=ingest_run.run_id,
        tenant_id=ingest_run.tenant_id,
        status=ingest_run.status,
        feed_version=ingest_run.feed_version,
        delivery_id=ingest_run.delivery_id,
        snapshot_date=ingest_run.snapshot_date,
        total_member_records=ingest_run.total_member_records,
        total_claim_records=ingest_run.total_claim_records,
        inserted_count=ingest_run.inserted_count,
        updated_count=ingest_run.updated_count,
        unchanged_count=ingest_run.unchanged_count,
        rejected_count=ingest_run.rejected_count,
        duplicate_count=ingest_run.duplicate_count,
        claims_inserted_count=ingest_run.claims_inserted_count,
        claims_updated_count=ingest_run.claims_updated_count,
        claims_unchanged_count=ingest_run.claims_unchanged_count,
        claims_rejected_count=ingest_run.claims_rejected_count,
        warning_count=ingest_run.warning_count,
        validation_summary=ingest_run.validation_summary,
        error_summary=ingest_run.error_summary,
        started_at=ingest_run.started_at,
        completed_at=ingest_run.completed_at,
    )


@router.post(
    "/ingest/v2",
    response_model=IngestRunResponse,
    status_code=status.HTTP_200_OK,
    summary="Run idempotent Atlasyn v2 ingestion with field-level timestamp merge",
)
def ingest_tenant_data_v2(
    tenant_id: str,
    request_body: IngestV2Request | None = None,
    _principal: AuthenticatedPrincipal = Depends(require_tenant_access),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> IngestRunResponse:
    inline_payload = request_body.payload if request_body else None
    file_path: Path | None = None
    if inline_payload is None:
        if request_body and request_body.data_dir:
            if not settings.allow_ingest_data_dir_override:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Custom data_dir overrides are disabled in this environment.",
                )
            file_path = Path(request_body.data_dir) / "members_v2_overlap.json"
        else:
            file_path = settings.resolve_data_dir() / "members_v2_overlap.json"

    try:
        ingest_run = run_ingestion_v2(
            session=db,
            tenant_id=tenant_id,
            payload=inline_payload,
            file_path=file_path,
            actor="api_ingest_v2",
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc

    return IngestRunResponse(
        run_id=ingest_run.run_id,
        tenant_id=ingest_run.tenant_id,
        status=ingest_run.status,
        feed_version=ingest_run.feed_version,
        delivery_id=ingest_run.delivery_id,
        snapshot_date=ingest_run.snapshot_date,
        total_member_records=ingest_run.total_member_records,
        total_claim_records=ingest_run.total_claim_records,
        inserted_count=ingest_run.inserted_count,
        updated_count=ingest_run.updated_count,
        unchanged_count=ingest_run.unchanged_count,
        rejected_count=ingest_run.rejected_count,
        duplicate_count=ingest_run.duplicate_count,
        claims_inserted_count=ingest_run.claims_inserted_count,
        claims_updated_count=ingest_run.claims_updated_count,
        claims_unchanged_count=ingest_run.claims_unchanged_count,
        claims_rejected_count=ingest_run.claims_rejected_count,
        warning_count=ingest_run.warning_count,
        validation_summary=ingest_run.validation_summary,
        error_summary=ingest_run.error_summary,
        started_at=ingest_run.started_at,
        completed_at=ingest_run.completed_at,
    )


@router.post(
    "/members/{member_id}/consent/clear-opt-out",
    response_model=ConsentClearanceResponse,
    status_code=status.HTTP_200_OK,
    summary="Explicit human-authorized clearance to lift a sticky opt-out restriction",
)
def clear_member_opt_out(
    tenant_id: str,
    member_id: str,
    payload: ConsentClearanceRequest,
    _principal: AuthenticatedPrincipal = Depends(require_tenant_access),
    db: Session = Depends(get_db),
) -> ConsentClearanceResponse:
    return clear_consent_opt_out_service(
        session=db,
        tenant_id=tenant_id,
        member_id=member_id,
        payload=payload,
        actor="api_consent_clearance",
    )


@router.get(
    "/members",
    response_model=MemberListResponse,
    summary="List members with pagination, care-manager filtering, and member ID search",
)
def list_members(
    tenant_id: str,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    care_manager: str | None = Query(default=None),
    search: str | None = Query(default=None, description="Substring search by member_id"),
    _principal: AuthenticatedPrincipal = Depends(require_tenant_access),
    db: Session = Depends(get_db),
) -> MemberListResponse:
    return list_members_service(
        session=db,
        tenant_id=tenant_id,
        page=page,
        page_size=page_size,
        care_manager=care_manager,
        search=search,
    )


@router.get(
    "/members/{member_id}",
    response_model=MemberDetailResponse,
    summary="Get stored member details, care gaps, claims, and contact outcomes",
)
def get_member_detail(
    tenant_id: str,
    member_id: str,
    _principal: AuthenticatedPrincipal = Depends(require_tenant_access),
    db: Session = Depends(get_db),
) -> MemberDetailResponse:
    return get_member_detail_service(session=db, tenant_id=tenant_id, member_id=member_id)


@router.get(
    "/worklist/{care_manager}",
    response_model=WorklistResponse,
    summary="Prioritized worklist for a care manager",
)
def get_worklist(
    tenant_id: str,
    care_manager: str,
    callable_only: bool = Query(default=False, description="When true, return only callable members."),
    _principal: AuthenticatedPrincipal = Depends(require_tenant_access),
    db: Session = Depends(get_db),
) -> WorklistResponse:
    decoded_cm = unquote(care_manager)
    return get_worklist_service(
        session=db,
        tenant_id=tenant_id,
        care_manager=decoded_cm,
        callable_only=callable_only,
    )


@router.post(
    "/members/{member_id}/outcomes",
    response_model=ContactOutcomeResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Record a contact outcome for a callable member",
)
def create_contact_outcome(
    tenant_id: str,
    member_id: str,
    payload: ContactOutcomeCreate,
    _principal: AuthenticatedPrincipal = Depends(require_tenant_access),
    db: Session = Depends(get_db),
) -> ContactOutcomeResponse:
    return record_contact_outcome_service(
        session=db,
        tenant_id=tenant_id,
        member_id=member_id,
        payload=payload,
        actor="api_outcome",
    )
