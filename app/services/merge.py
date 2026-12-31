"""Field-level timestamp-precedence merge engine for Atlasyn v1 and v2 member feeds.

Merge invariants:
1. Per-field source_updated_at comparison: strictly newer timestamp wins.
2. v1 records carry no source_updated_at and are strictly older than every v2 record.
3. A late v1 delivery NEVER overwrites fields already written by a v2 record.
4. Consent is a sticky opt-out: if either version indicates do-not-contact / phone=false / revoked,
   the restriction is preserved across all future deliveries.
5. A v2 consent.outreach="granted" value NEVER automatically lifts an existing opt-out.
6. A v2 null value means unknown/not supplied; existing golden-record values are preserved.
7. Only an explicit human-authorized clearance workflow may lift a sticky opt-out.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

from app.core.validators import compute_canonical_hash, parse_iso_timestamp_utc
from app.models import Member


def _parse_ts(ts_str: str | None) -> datetime | None:
    if not ts_str:
        return None
    dt, err = parse_iso_timestamp_utc(ts_str)
    if err or dt is None:
        return None
    return dt


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _is_incoming_newer(incoming_ts: datetime | None, existing_ts_str: str | None) -> bool:
    """
    Determine whether an incoming field update beats the existing stored field timestamp.
    - Incoming v1 (incoming_ts is None): wins ONLY if existing field has NO v2 timestamp.
    - Incoming v2 (incoming_ts is UTC datetime): wins if existing has NO timestamp, or incoming > existing.
    """
    existing_ts = _parse_ts(existing_ts_str)
    if incoming_ts is None:
        return existing_ts is None
    if existing_ts is None:
        return True
    return incoming_ts > existing_ts


def _is_restricted_consent(
    *,
    consent_opt_out_sticky: bool | None,
    do_not_contact: bool | None,
    consent_phone: bool | None,
    consent_outreach: str | None,
) -> bool:
    if consent_opt_out_sticky is True:
        return True
    if do_not_contact is True:
        return True
    if consent_phone is False:
        return True
    if isinstance(consent_outreach, str) and consent_outreach.strip().lower() == "revoked":
        return True
    return False


def _merge_canonical_hash(row: dict[str, Any], open_gaps: list[str]) -> str:
    return compute_canonical_hash(
        {
            "member_id": row["member_id"],
            "first_name": row["first_name"],
            "last_name": row["last_name"],
            "sex": row.get("sex"),
            "birth_year": row.get("birth_year"),
            "preferred_language": row.get("preferred_language"),
            "phone_raw": row.get("phone_raw"),
            "care_manager": row["care_manager"],
            "risk_score": str(row["risk_score"]),
            "open_gaps": sorted(open_gaps),
            "last_contact_at_raw": row.get("last_contact_at_raw"),
            "last_contact_outcome": row.get("last_contact_outcome"),
            "contact_prefs_raw": row.get("contact_prefs_raw"),
            "consent_phone": row.get("consent_phone"),
            "consent_sms": row.get("consent_sms"),
            "do_not_contact": row.get("do_not_contact"),
            "consent_outreach": row.get("consent_outreach"),
            "consent_opt_out_sticky": bool(row.get("consent_opt_out_sticky", False)),
            "deceased_date": row["deceased_date"].isoformat() if isinstance(row.get("deceased_date"), date) else row.get("deceased_date"),
            "feed_version": row.get("feed_version"),
            "source_updated_at_utc": row["source_updated_at_utc"].isoformat() if isinstance(row.get("source_updated_at_utc"), datetime) else None,
            "field_timestamps": row.get("field_timestamps") or {},
        }
    )


def merge_into_golden_record(
    *,
    existing: Member | None,
    existing_gaps: list[str],
    incoming_row: dict[str, Any],
    incoming_gaps: list[str] | None,
    feed_version: str,
    source_updated_at_utc: datetime | None,
) -> tuple[dict[str, Any], list[str], list[str], str]:
    """
    Merge an incoming normalized v1 or v2 member record into the existing golden record.

    Returns: (merged_row_dict, merged_open_gaps, warnings, action)
             where action is "inserted", "updated", or "unchanged".
    """
    incoming_ts = _as_utc(source_updated_at_utc)
    incoming_ts_iso = incoming_ts.isoformat() if incoming_ts else None
    warnings: list[str] = []

    incoming_restricted = _is_restricted_consent(
        consent_opt_out_sticky=incoming_row.get("consent_opt_out_sticky"),
        do_not_contact=incoming_row.get("do_not_contact"),
        consent_phone=incoming_row.get("consent_phone"),
        consent_outreach=incoming_row.get("consent_outreach"),
    )

    if existing is None:
        merged = dict(incoming_row)
        merged["feed_version"] = feed_version
        merged["source_updated_at_utc"] = incoming_ts
        merged_gaps = sorted(set(incoming_gaps or []))
        merged["open_gap_count"] = len(merged_gaps)
        field_ts: dict[str, str] = {}
        if incoming_ts_iso:
            for field_name, val in (
                ("first_name", merged.get("first_name")),
                ("last_name", merged.get("last_name")),
                ("sex", merged.get("sex")),
                ("birth_year", merged.get("birth_year")),
                ("preferred_language", merged.get("preferred_language")),
                ("phone_raw", merged.get("phone_raw")),
                ("care_manager", merged.get("care_manager")),
                ("risk_score", merged.get("risk_score")),
                ("open_gaps", incoming_gaps),
                ("last_contact_at", merged.get("last_contact_at_raw")),
                ("last_contact_outcome", merged.get("last_contact_outcome")),
                ("deceased_date", merged.get("deceased_date")),
                ("consent", merged.get("consent_outreach") or merged.get("contact_prefs_raw")),
            ):
                if val is not None:
                    field_ts[field_name] = incoming_ts_iso
        merged["field_timestamps"] = field_ts

        # Mark sticky opt-out immediately if initial record is opted-out/revoked/phone=false
        if incoming_restricted:
            merged["consent_opt_out_sticky"] = True
            if feed_version == "2":
                merged["do_not_contact"] = True
                merged["consent_phone"] = False
                merged["consent_outreach"] = "revoked"
                merged["contact_prefs_raw"] = {
                    "phone": False,
                    "sms": False,
                    "do_not_contact": True,
                    "outreach": "revoked",
                }
            else:
                # Preserve source v1 contact_prefs_raw verbatim (no silent mutation of raw source flags)
                merged["consent_outreach"] = None
        else:
            merged["consent_opt_out_sticky"] = False
            if feed_version == "2" and merged.get("consent_outreach") == "granted":
                merged["consent_phone"] = True
                merged["do_not_contact"] = False
                merged["contact_prefs_raw"] = {
                    "phone": True,
                    "sms": False,
                    "do_not_contact": False,
                    "outreach": "granted",
                }

        merged["payload_hash"] = _merge_canonical_hash(merged, merged_gaps)
        return merged, merged_gaps, warnings, "inserted"

    # Existing golden record present — perform field-by-field merge.
    field_ts = dict(existing.field_timestamps or {})
    existing_gaps_sorted = sorted(set(existing_gaps))

    merged: dict[str, Any] = {
        "tenant_id": existing.tenant_id,
        "member_id": existing.member_id,
        "first_name": existing.first_name,
        "last_name": existing.last_name,
        "sex": existing.sex,
        "birth_year": existing.birth_year,
        "preferred_language": existing.preferred_language,
        "phone_raw": existing.phone_raw,
        "phone_valid": existing.phone_valid,
        "phone_issue": existing.phone_issue,
        "care_manager": existing.care_manager,
        "risk_score": existing.risk_score,
        "open_gap_count": existing.open_gap_count,
        "last_contact_at_raw": existing.last_contact_at_raw,
        "last_contact_at_utc": _as_utc(existing.last_contact_at_utc),
        "last_contact_outcome": existing.last_contact_outcome,
        "timestamp_after_snapshot": existing.timestamp_after_snapshot,
        "contact_prefs_raw": dict(existing.contact_prefs_raw) if isinstance(existing.contact_prefs_raw, dict) else None,
        "consent_phone": existing.consent_phone,
        "consent_sms": existing.consent_sms,
        "do_not_contact": existing.do_not_contact,
        "consent_outreach": existing.consent_outreach,
        "consent_opt_out_sticky": bool(existing.consent_opt_out_sticky),
        "consent_cleared_at": _as_utc(existing.consent_cleared_at),
        "consent_cleared_by": existing.consent_cleared_by,
        "deceased_date": existing.deceased_date,
        "source_snapshot_date": existing.source_snapshot_date,
        "source_page": existing.source_page,
        "feed_version": existing.feed_version or "1",
        "source_updated_at_utc": _as_utc(existing.source_updated_at_utc),
        "field_timestamps": field_ts,
        "data_quality_flags": list(existing.data_quality_flags or []),
    }

    existing_max_ts = merged["source_updated_at_utc"]
    any_field_updated = False
    is_v2_incoming = feed_version == "2"

    def _maybe_update_scalar(field_key: str, row_key: str, *, allow_null_in_v1: bool = False) -> bool:
        nonlocal any_field_updated
        incoming_val = incoming_row.get(row_key)
        # Rule 6: v2 null means unknown/not supplied -> preserve existing value.
        if incoming_val is None and (is_v2_incoming or not allow_null_in_v1):
            return False
        if not _is_incoming_newer(incoming_ts, field_ts.get(field_key)):
            return False
        old_val = merged.get(row_key)
        if incoming_val != old_val:
            merged[row_key] = incoming_val
            any_field_updated = True
        if incoming_ts_iso and field_ts.get(field_key) != incoming_ts_iso:
            # Record timestamp even if incoming v2 value confirms existing value,
            # so a late v1 or older v2 cannot later revert it.
            field_ts[field_key] = incoming_ts_iso
            any_field_updated = True
        return True

    _maybe_update_scalar("first_name", "first_name")
    _maybe_update_scalar("last_name", "last_name")
    _maybe_update_scalar("sex", "sex")
    _maybe_update_scalar("birth_year", "birth_year")
    _maybe_update_scalar("preferred_language", "preferred_language")
    if _maybe_update_scalar("phone_raw", "phone_raw"):
        merged["phone_valid"] = incoming_row.get("phone_valid", merged["phone_valid"])
        merged["phone_issue"] = incoming_row.get("phone_issue")
    _maybe_update_scalar("care_manager", "care_manager")
    if incoming_row.get("risk_score") is not None and _is_incoming_newer(incoming_ts, field_ts.get("risk_score")):
        new_risk = Decimal(str(incoming_row["risk_score"])).quantize(Decimal("0.0001"))
        if new_risk != Decimal(str(merged["risk_score"])).quantize(Decimal("0.0001")):
            merged["risk_score"] = new_risk
            any_field_updated = True
        if incoming_ts_iso and field_ts.get("risk_score") != incoming_ts_iso:
            field_ts["risk_score"] = incoming_ts_iso
            any_field_updated = True

    # Open gaps merge
    merged_gaps = existing_gaps_sorted
    if incoming_gaps is not None and _is_incoming_newer(incoming_ts, field_ts.get("open_gaps")):
        normalized_in = sorted(set(incoming_gaps))
        if normalized_in != existing_gaps_sorted:
            merged_gaps = normalized_in
            merged["open_gap_count"] = len(merged_gaps)
            any_field_updated = True
        if incoming_ts_iso and field_ts.get("open_gaps") != incoming_ts_iso:
            field_ts["open_gaps"] = incoming_ts_iso
            any_field_updated = True

    # last_contact.at & last_contact.outcome (independent null checks -> Rule 6)
    if incoming_row.get("last_contact_at_raw") is not None and _is_incoming_newer(
        incoming_ts, field_ts.get("last_contact_at")
    ):
        if incoming_row["last_contact_at_raw"] != merged["last_contact_at_raw"]:
            merged["last_contact_at_raw"] = incoming_row["last_contact_at_raw"]
            merged["last_contact_at_utc"] = _as_utc(incoming_row.get("last_contact_at_utc"))
            merged["timestamp_after_snapshot"] = bool(incoming_row.get("timestamp_after_snapshot", False))
            any_field_updated = True
        if incoming_ts_iso and field_ts.get("last_contact_at") != incoming_ts_iso:
            field_ts["last_contact_at"] = incoming_ts_iso
            any_field_updated = True

    _maybe_update_scalar("last_contact_outcome", "last_contact_outcome")
    _maybe_update_scalar("deceased_date", "deceased_date")

    # Sticky consent opt-out merge (Rules 4, 5, 7)
    existing_restricted = _is_restricted_consent(
        consent_opt_out_sticky=merged["consent_opt_out_sticky"],
        do_not_contact=merged["do_not_contact"],
        consent_phone=merged["consent_phone"],
        consent_outreach=merged["consent_outreach"],
    )

    incoming_outreach = incoming_row.get("consent_outreach")
    if incoming_restricted:
        # Opt-out ALWAYS wins, even from a late v1 or older v2 delivery!
        if not existing_restricted or not merged["consent_opt_out_sticky"]:
            merged["consent_opt_out_sticky"] = True
            any_field_updated = True
        if is_v2_incoming:
            if merged["do_not_contact"] is not True or merged["consent_phone"] is not False or merged["consent_outreach"] != "revoked":
                any_field_updated = True
            merged["do_not_contact"] = True
            merged["consent_phone"] = False
            merged["consent_outreach"] = "revoked"
            prefs = dict(merged["contact_prefs_raw"]) if isinstance(merged.get("contact_prefs_raw"), dict) else {}
            prefs.setdefault("sms", bool(merged.get("consent_sms")) if isinstance(merged.get("consent_sms"), bool) else False)
            prefs["do_not_contact"] = True
            prefs["phone"] = False
            prefs["outreach"] = "revoked"
            if prefs != merged["contact_prefs_raw"]:
                merged["contact_prefs_raw"] = prefs
                any_field_updated = True
        elif not existing_restricted:
            # Late v1 opt-out arriving after v2 granted: apply opt-out without erasing v2 non-consent fields
            merged["do_not_contact"] = True if incoming_row.get("do_not_contact") is True else merged["do_not_contact"]
            merged["consent_phone"] = False if incoming_row.get("consent_phone") is False else merged["consent_phone"]
            prefs = dict(merged["contact_prefs_raw"]) if isinstance(merged.get("contact_prefs_raw"), dict) else {}
            if incoming_row.get("do_not_contact") is True:
                prefs["do_not_contact"] = True
            if incoming_row.get("consent_phone") is False:
                prefs["phone"] = False
            prefs["outreach"] = "revoked"
            merged["consent_outreach"] = "revoked"
            merged["contact_prefs_raw"] = prefs
            any_field_updated = True
        if incoming_ts_iso and _is_incoming_newer(incoming_ts, field_ts.get("consent")):
            field_ts["consent"] = incoming_ts_iso
            any_field_updated = True
    elif existing_restricted:
        # Rule 5: A v2 "granted" (or v1 phone=true) MUST NEVER lift an existing opt-out!
        if incoming_outreach == "granted" or (
            not is_v2_incoming
            and incoming_row.get("consent_phone") is True
            and incoming_row.get("do_not_contact") is False
        ):
            warnings.append("consent_granted_blocked_by_sticky_opt_out")
        if not merged["consent_opt_out_sticky"]:
            merged["consent_opt_out_sticky"] = True
            any_field_updated = True
    else:
        # Neither existing nor incoming is restricted.
        has_incoming_consent = (
            (is_v2_incoming and incoming_outreach == "granted")
            or (not is_v2_incoming and incoming_row.get("contact_prefs_raw") is not None)
        )
        if has_incoming_consent and _is_incoming_newer(incoming_ts, field_ts.get("consent")):
            existing_sms = merged.get("consent_sms")
            if is_v2_incoming:
                new_sms = existing_sms if isinstance(existing_sms, bool) else False
                new_prefs = {
                    "phone": True,
                    "sms": new_sms,
                    "do_not_contact": False,
                    "outreach": "granted",
                }
                if merged["consent_phone"] is not True or merged["do_not_contact"] is not False or merged["consent_outreach"] != "granted":
                    any_field_updated = True
                merged["consent_phone"] = True
                merged["consent_sms"] = existing_sms
                merged["do_not_contact"] = False
                merged["consent_outreach"] = "granted"
                if new_prefs != merged["contact_prefs_raw"]:
                    merged["contact_prefs_raw"] = new_prefs
                    any_field_updated = True
            else:
                new_prefs = incoming_row.get("contact_prefs_raw")
                if new_prefs != merged["contact_prefs_raw"]:
                    merged["contact_prefs_raw"] = new_prefs
                    merged["consent_phone"] = incoming_row.get("consent_phone")
                    merged["consent_sms"] = incoming_row.get("consent_sms")
                    merged["do_not_contact"] = incoming_row.get("do_not_contact")
                    any_field_updated = True
            if incoming_ts_iso and field_ts.get("consent") != incoming_ts_iso:
                field_ts["consent"] = incoming_ts_iso
                any_field_updated = True

    # Track highest feed_version and source_updated_at_utc seen (never regress v2 -> v1)
    if incoming_ts is not None and (existing_max_ts is None or incoming_ts > existing_max_ts):
        merged["source_updated_at_utc"] = incoming_ts
        merged["feed_version"] = "2"
        any_field_updated = True
    elif is_v2_incoming and merged["feed_version"] != "2":
        merged["feed_version"] = "2"
        any_field_updated = True

    # Keep snapshot/page metadata when a v1 record arrives without overwriting v2 timestamped fields
    if not is_v2_incoming:
        if incoming_row.get("source_snapshot_date") and merged["source_snapshot_date"] is None:
            merged["source_snapshot_date"] = incoming_row["source_snapshot_date"]
            any_field_updated = True
        if incoming_row.get("source_page") is not None and merged["source_page"] is None:
            merged["source_page"] = incoming_row["source_page"]
            any_field_updated = True

    # Merge quality flags cleanly (preserve invalid phone flag only while phone remains invalid)
    new_flags = {f for f in merged["data_quality_flags"] if not f.startswith("invalid_phone:")}
    if not merged["phone_valid"] and merged.get("phone_issue"):
        new_flags.add(f"invalid_phone:{merged['phone_issue']}")
    for f in incoming_row.get("data_quality_flags") or []:
        if f.startswith("invalid_phone:") and merged["phone_valid"]:
            continue
        if f == "missing_or_malformed_consent" and merged["consent_outreach"] == "granted":
            continue
        if f == "timestamp_after_snapshot" and not merged["timestamp_after_snapshot"]:
            continue
        new_flags.add(f)
    if warnings:
        new_flags.update(warnings)
    if not merged["phone_valid"]:
        new_flags.discard("phone_repaired_by_v2")
    sorted_flags = sorted(new_flags)
    merged["data_quality_flags"] = sorted_flags

    merged["field_timestamps"] = field_ts
    new_hash = _merge_canonical_hash(merged, merged_gaps)
    merged["payload_hash"] = new_hash

    if not any_field_updated or new_hash == existing.payload_hash:
        return merged, merged_gaps, warnings, "unchanged"
    return merged, merged_gaps, warnings, "updated"
