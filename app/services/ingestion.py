"""Idempotent, transaction-safe ingestion service for member pages and recent claims."""

from __future__ import annotations

import json
import logging
import uuid
from collections import defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.core.validators import (
    REQUIRED_MEMBER_FIELDS,
    classify_phone,
    compute_canonical_hash,
    parse_iso_date,
    parse_iso_timestamp_utc,
    parse_risk_score,
)
from app.models import IngestRun
from app.repositories.store import (
    AuditRepository,
    ClaimRepository,
    MemberRepository,
    TenantRepository,
)

logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _discover_member_pages(data_dir: Path) -> list[Path]:
    return sorted(data_dir.glob("members_page_*.json"))


def _validate_and_normalize_member(
    *,
    tenant_id: str,
    raw: dict[str, Any],
    snapshot_date: date | None,
    source_page: int | None,
) -> tuple[dict[str, Any] | None, list[str], list[str], str | None]:
    """
    Validate a raw member object while preserving source values verbatim.
    Returns (normalized_row, open_gaps, quality_flags, rejection_reason).
    """
    if not isinstance(raw, dict):
        return None, [], [], "member_record_not_object"

    for field in REQUIRED_MEMBER_FIELDS:
        if field not in raw or raw[field] is None or (isinstance(raw[field], str) and raw[field].strip() == ""):
            return None, [], [], f"missing_required_field:{field}"

    member_id = str(raw["member_id"]).strip()
    if not member_id:
        return None, [], [], "empty_member_id"

    open_gaps_raw = raw.get("open_gaps")
    if not isinstance(open_gaps_raw, list) or not all(isinstance(g, str) and g.strip() for g in open_gaps_raw):
        return None, [], [], "invalid_open_gaps"
    open_gaps = sorted({g.strip() for g in open_gaps_raw})

    risk_score, risk_err = parse_risk_score(raw.get("risk_score"))
    if risk_err or risk_score is None:
        return None, [], [], risk_err or "invalid_risk_score"

    flags: list[str] = []

    # Phone validation (DO NOT silently repair raw value)
    phone_raw = raw.get("phone") if isinstance(raw.get("phone"), str) else (
        None if raw.get("phone") is None else str(raw.get("phone"))
    )
    phone_valid, phone_issue = classify_phone(raw.get("phone"))
    if not phone_valid and phone_issue:
        flags.append(f"invalid_phone:{phone_issue}")

    # Timestamp validation & UTC normalization (preserve raw string)
    last_contact_at_raw = raw.get("last_contact_at")
    last_contact_at_utc, ts_err = parse_iso_timestamp_utc(last_contact_at_raw)
    if ts_err:
        flags.append(ts_err)
    ts_after_snapshot = False
    if last_contact_at_utc is not None and snapshot_date is not None:
        if last_contact_at_utc.date() > snapshot_date:
            ts_after_snapshot = True
            flags.append("timestamp_after_snapshot")

    # Deceased date parsing
    deceased_date, deceased_err = parse_iso_date(raw.get("deceased_date"))
    if deceased_err:
        flags.append("invalid_deceased_date")

    # Consent parsing (fail-closed: malformed/absent values remain None)
    prefs_raw = raw.get("contact_prefs")
    consent_phone: bool | None = None
    consent_sms: bool | None = None
    do_not_contact: bool | None = None
    if isinstance(prefs_raw, dict):
        if isinstance(prefs_raw.get("phone"), bool):
            consent_phone = prefs_raw["phone"]
        if isinstance(prefs_raw.get("sms"), bool):
            consent_sms = prefs_raw["sms"]
        if isinstance(prefs_raw.get("do_not_contact"), bool):
            do_not_contact = prefs_raw["do_not_contact"]
        if consent_phone is None or do_not_contact is None:
            flags.append("missing_or_malformed_consent")
    else:
        prefs_raw = None
        flags.append("missing_or_malformed_consent")

    birth_year_val = raw.get("birth_year")
    birth_year = int(birth_year_val) if isinstance(birth_year_val, int) and not isinstance(birth_year_val, bool) else None
    if raw.get("birth_year") is not None and birth_year is None:
        flags.append("invalid_birth_year")

    canonical_payload = {
        "member_id": member_id,
        "first_name": str(raw["first_name"]),
        "last_name": str(raw["last_name"]),
        "sex": raw.get("sex"),
        "birth_year": birth_year,
        "preferred_language": raw.get("preferred_language"),
        "phone_raw": phone_raw,
        "care_manager": str(raw["care_manager"]),
        "risk_score": str(risk_score),
        "open_gaps": open_gaps,
        "last_contact_at_raw": last_contact_at_raw if isinstance(last_contact_at_raw, str) else None,
        "last_contact_outcome": raw.get("last_contact_outcome"),
        "contact_prefs_raw": prefs_raw,
        "deceased_date": deceased_date.isoformat() if deceased_date else None,
    }
    payload_hash = compute_canonical_hash(canonical_payload)

    normalized_row = {
        "tenant_id": tenant_id,
        "member_id": member_id,
        "first_name": str(raw["first_name"]),
        "last_name": str(raw["last_name"]),
        "sex": raw.get("sex"),
        "birth_year": birth_year,
        "preferred_language": raw.get("preferred_language"),
        "phone_raw": phone_raw,
        "phone_valid": phone_valid,
        "phone_issue": phone_issue,
        "care_manager": str(raw["care_manager"]),
        "risk_score": risk_score,
        "open_gap_count": len(open_gaps),
        "last_contact_at_raw": last_contact_at_raw if isinstance(last_contact_at_raw, str) else None,
        "last_contact_at_utc": last_contact_at_utc,
        "last_contact_outcome": raw.get("last_contact_outcome"),
        "timestamp_after_snapshot": ts_after_snapshot,
        "contact_prefs_raw": prefs_raw,
        "consent_phone": consent_phone,
        "consent_sms": consent_sms,
        "do_not_contact": do_not_contact,
        "deceased_date": deceased_date,
        "source_snapshot_date": snapshot_date,
        "source_page": source_page,
        "payload_hash": payload_hash,
        "data_quality_flags": sorted(set(flags)),
    }
    return normalized_row, open_gaps, flags, None


def _detect_probable_duplicate_pairs(rows: list[dict[str, Any]]) -> list[list[str]]:
    groups: dict[tuple[Any, ...], list[str]] = defaultdict(list)
    for row in rows:
        ts_utc = row.get("last_contact_at_utc")
        ts_key = ts_utc.isoformat() if isinstance(ts_utc, datetime) else None
        key = (
            row.get("last_name"),
            row.get("birth_year"),
            row.get("phone_raw"),
            str(row.get("risk_score")),
            row.get("open_gap_count"),
            ts_key,
        )
        groups[key].append(row["member_id"])
    return [sorted(ids) for ids in groups.values() if len(ids) > 1]


def run_ingestion(
    *,
    session: Session,
    tenant_id: str,
    data_dir: Path,
    actor: str | None = None,
) -> IngestRun:
    """
    Execute an idempotent, transaction-safe ingest-and-merge run for a tenant.
    - Reads metadata.json, members_page_*.json, and recent_claims.json from data_dir.
    - Uses upserts keyed by (tenant_id, member_id) and natural claim keys.
    - Never deletes or overwrites existing contact_outcomes.
    - Records full metrics and PII-safe validation summaries in ingest_runs.
    """
    run_id = str(uuid.uuid4())
    started_at = _utcnow()

    tenant_repo = TenantRepository(session)
    member_repo = MemberRepository(session)
    claim_repo = ClaimRepository(session)
    audit_repo = AuditRepository(session)

    # Ensure tenant exists before recording ingest_run
    tenant_repo.upsert_tenant(tenant_id=tenant_id, display_name=tenant_id.replace("-", " ").title())

    ingest_run = IngestRun(
        run_id=run_id,
        tenant_id=tenant_id,
        status="running",
        source_path=str(data_dir),
        started_at=started_at,
    )
    session.add(ingest_run)
    session.commit()

    try:
        if not data_dir.exists() or not data_dir.is_dir():
            raise FileNotFoundError(f"Ingestion directory does not exist: {data_dir}")

        member_page_files = _discover_member_pages(data_dir)
        if not member_page_files:
            raise FileNotFoundError(f"No members_page_*.json files found in {data_dir}")

        metadata: dict[str, Any] = {}
        metadata_path = data_dir / "metadata.json"
        if metadata_path.exists():
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))

        claims_path = data_dir / "recent_claims.json"
        raw_claims: list[dict[str, Any]] = []
        if claims_path.exists():
            claims_payload = json.loads(claims_path.read_text(encoding="utf-8"))
            raw_claims = claims_payload.get("data", []) if isinstance(claims_payload, dict) else []

        # Collect and validate all pages first inside memory, then commit atomically in DB.
        snapshot_date: date | None = None
        total_member_records = 0
        seen_member_ids: set[str] = set()
        duplicate_count = 0
        rejected_count = 0
        warning_count = 0
        invalid_phone_ids: list[str] = []
        post_snapshot_ids: list[str] = []
        consent_issue_ids: list[str] = []
        rejected_reasons: list[dict[str, Any]] = []
        validated_members: list[tuple[dict[str, Any], list[str]]] = []

        for page_path in member_page_files:
            page_payload = json.loads(page_path.read_text(encoding="utf-8"))
            page_num = page_payload.get("page") if isinstance(page_payload.get("page"), int) else None
            page_snapshot, _ = parse_iso_date(page_payload.get("snapshot_date"))
            if page_snapshot and snapshot_date is None:
                snapshot_date = page_snapshot

            records = page_payload.get("data", [])
            if not isinstance(records, list):
                raise ValueError(f"Invalid member page structure in {page_path.name}: 'data' must be a list")

            for raw_member in records:
                total_member_records += 1
                row, open_gaps, flags, reject_reason = _validate_and_normalize_member(
                    tenant_id=tenant_id,
                    raw=raw_member,
                    snapshot_date=page_snapshot or snapshot_date,
                    source_page=page_num,
                )
                if reject_reason or row is None:
                    rejected_count += 1
                    rejected_reasons.append(
                        {
                            "record_type": "member",
                            "page": page_num,
                            "member_id": raw_member.get("member_id") if isinstance(raw_member, dict) else None,
                            "reason": reject_reason or "invalid_record",
                        }
                    )
                    continue

                mid = row["member_id"]
                if mid in seen_member_ids:
                    duplicate_count += 1
                    continue
                seen_member_ids.add(mid)

                if flags:
                    warning_count += len(flags)
                    if not row["phone_valid"]:
                        invalid_phone_ids.append(mid)
                    if row["timestamp_after_snapshot"]:
                        post_snapshot_ids.append(mid)
                    if "missing_or_malformed_consent" in flags:
                        consent_issue_ids.append(mid)

                validated_members.append((row, open_gaps))

        probable_duplicates = _detect_probable_duplicate_pairs([row for row, _ in validated_members])
        if probable_duplicates:
            dup_id_set = {mid for pair in probable_duplicates for mid in pair}
            for row, _ in validated_members:
                if row["member_id"] in dup_id_set and "probable_duplicate_pair" not in row["data_quality_flags"]:
                    row["data_quality_flags"] = sorted({*row["data_quality_flags"], "probable_duplicate_pair"})

        # Atomic transaction: update tenant metadata, upsert members & gaps, upsert claims, finalize run.
        inserted_count = 0
        updated_count = 0
        unchanged_count = 0
        claims_inserted = 0
        claims_updated = 0
        claims_unchanged = 0
        claims_rejected = 0

        tenant_repo.upsert_tenant(
            tenant_id=tenant_id,
            display_name=tenant_id.replace("-", " ").title(),
            api_version=metadata.get("api_version") if isinstance(metadata, dict) else None,
            snapshot_date=snapshot_date,
        )

        for row, open_gaps in validated_members:
            outcome = member_repo.upsert_member_record(row)
            if outcome == "inserted":
                inserted_count += 1
            elif outcome == "updated":
                updated_count += 1
            else:
                unchanged_count += 1
            member_repo.replace_member_gaps(
                tenant_id=tenant_id,
                member_id=row["member_id"],
                measure_codes=open_gaps,
                snapshot_date=snapshot_date,
            )

        known_member_ids = member_repo.existing_member_id_set(tenant_id)
        for raw_claim in raw_claims:
            if not isinstance(raw_claim, dict):
                claims_rejected += 1
                rejected_reasons.append({"record_type": "claim", "reason": "claim_not_object"})
                continue
            mid = str(raw_claim.get("member_id", "")).strip()
            code = str(raw_claim.get("code", "")).strip()
            service_date, svc_err = parse_iso_date(raw_claim.get("service_date"))
            received_date, rcv_err = parse_iso_date(raw_claim.get("received_date"))
            if not mid or not code or svc_err or rcv_err or service_date is None or received_date is None:
                claims_rejected += 1
                rejected_reasons.append({"record_type": "claim", "member_id": mid or None, "reason": "invalid_claim_fields"})
                continue
            if mid not in known_member_ids:
                claims_rejected += 1
                rejected_reasons.append({"record_type": "claim", "member_id": mid, "reason": "unknown_member_id"})
                continue

            note = str(raw_claim["note"]) if raw_claim.get("note") is not None else None
            claim_hash = compute_canonical_hash(
                {
                    "member_id": mid,
                    "code": code,
                    "service_date": service_date.isoformat(),
                    "received_date": received_date.isoformat(),
                    "note": note,
                }
            )
            claim_outcome = claim_repo.upsert_claim(
                {
                    "tenant_id": tenant_id,
                    "member_id": mid,
                    "code": code,
                    "service_date": service_date,
                    "received_date": received_date,
                    "note": note,
                    "payload_hash": claim_hash,
                }
            )
            if claim_outcome == "inserted":
                claims_inserted += 1
            elif claim_outcome == "updated":
                claims_updated += 1
            else:
                claims_unchanged += 1

        total_rejected = rejected_count + claims_rejected
        final_status = "completed_with_warnings" if (total_rejected > 0 or warning_count > 0 or duplicate_count > 0) else "completed"

        validation_summary = {
            "pages_processed": len(member_page_files),
            "invalid_phone_member_ids": sorted(invalid_phone_ids),
            "post_snapshot_timestamp_member_ids": sorted(post_snapshot_ids),
            "consent_issue_member_ids": sorted(consent_issue_ids),
            "probable_duplicate_pairs": probable_duplicates,
            "rejected_details": rejected_reasons[:50],
        }

        ingest_run.status = final_status
        ingest_run.snapshot_date = snapshot_date
        ingest_run.total_member_records = total_member_records
        ingest_run.total_claim_records = len(raw_claims)
        ingest_run.inserted_count = inserted_count
        ingest_run.updated_count = updated_count
        ingest_run.unchanged_count = unchanged_count
        ingest_run.rejected_count = total_rejected
        ingest_run.duplicate_count = duplicate_count
        ingest_run.claims_inserted_count = claims_inserted
        ingest_run.claims_updated_count = claims_updated
        ingest_run.claims_unchanged_count = claims_unchanged
        ingest_run.claims_rejected_count = claims_rejected
        ingest_run.warning_count = warning_count
        ingest_run.validation_summary = validation_summary
        ingest_run.completed_at = _utcnow()

        audit_repo.record(
            event_id=str(uuid.uuid4()),
            tenant_id=tenant_id,
            event_type=f"ingest.{final_status}",
            entity_type="ingest_run",
            entity_id=run_id,
            actor=actor,
            details={
                "inserted": inserted_count,
                "updated": updated_count,
                "unchanged": unchanged_count,
                "rejected": total_rejected,
                "duplicates": duplicate_count,
                "warnings": warning_count,
                "claims_inserted": claims_inserted,
                "claims_unchanged": claims_unchanged,
                "claims_rejected": claims_rejected,
            },
        )
        session.commit()

        logger.info(
            "Ingestion run finished",
            extra={
                "safe_fields": {
                    "tenant_id": tenant_id,
                    "run_id": run_id,
                    "status": final_status,
                    "inserted": inserted_count,
                    "updated": updated_count,
                    "unchanged": unchanged_count,
                    "rejected": total_rejected,
                    "duplicates": duplicate_count,
                    "claims_inserted": claims_inserted,
                }
            },
        )
        return ingest_run

    except Exception as exc:
        session.rollback()
        failed_run = session.get(IngestRun, ingest_run.id)
        if failed_run is not None:
            failed_run.status = "failed"
            failed_run.error_summary = f"{type(exc).__name__}: {str(exc)[:800]}"
            failed_run.completed_at = _utcnow()
            audit_repo.record(
                event_id=str(uuid.uuid4()),
                tenant_id=tenant_id,
                event_type="ingest.failed",
                entity_type="ingest_run",
                entity_id=run_id,
                actor=actor,
                details={"error_type": type(exc).__name__},
            )
            session.commit()
        logger.error(
            "Ingestion run failed",
            extra={"safe_fields": {"tenant_id": tenant_id, "run_id": run_id, "error_type": type(exc).__name__}},
        )
        raise
