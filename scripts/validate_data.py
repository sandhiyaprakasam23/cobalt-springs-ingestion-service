"""Validate source JSON files in data/ and emit a PII-safe data quality report."""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

PHONE_PATTERN = re.compile(r"^\(\d{3}\) \d{3}-\d{4}$")
REQUIRED_MEMBER_FIELDS = (
    "member_id",
    "first_name",
    "last_name",
    "sex",
    "birth_year",
    "preferred_language",
    "phone",
    "care_manager",
    "risk_score",
    "open_gaps",
    "contact_prefs",
)
EXPECTED_FILES = [
    "metadata.json",
    "recent_claims.json",
    "members_page_1.json",
    "members_page_2.json",
    "members_page_3.json",
    "members_page_4.json",
    "members_page_5.json",
]


def _parse_iso_ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _classify_phone(value: Any) -> str | None:
    if value is None:
        return "null"
    if not isinstance(value, str):
        return "non_string"
    if value.strip() == "":
        return "empty"
    if value.strip().upper() in {"N/A", "NA", "NONE", "UNKNOWN"}:
        return "placeholder_text"
    digits = re.sub(r"\D", "", value)
    if digits and set(digits) == {"0"}:
        return "all_zeros"
    if not PHONE_PATTERN.match(value):
        return "malformed_format"
    return None


def analyze_directory(data_dir: Path) -> dict[str, Any]:
    file_status = {}
    for name in EXPECTED_FILES:
        path = data_dir / name
        file_status[name] = {"exists": path.exists(), "bytes": path.stat().st_size if path.exists() else 0}

    metadata = json.loads((data_dir / "metadata.json").read_text(encoding="utf-8"))
    claims_payload = json.loads((data_dir / "recent_claims.json").read_text(encoding="utf-8"))
    claims = claims_payload.get("data", [])

    members: list[tuple[int, dict[str, Any]]] = []
    page_counts: dict[str, int] = {}
    page_metadata: list[dict[str, Any]] = []
    snapshot_dates: set[str] = set()

    for page_num in range(1, 6):
        fname = f"members_page_{page_num}.json"
        payload = json.loads((data_dir / fname).read_text(encoding="utf-8"))
        rows = payload.get("data", [])
        page_counts[fname] = len(rows)
        if payload.get("snapshot_date"):
            snapshot_dates.add(payload["snapshot_date"])
        page_metadata.append(
            {
                "file": fname,
                "snapshot_date": payload.get("snapshot_date"),
                "page": payload.get("page"),
                "page_size": payload.get("page_size"),
                "actual_count": len(rows),
                "total_pages": payload.get("total_pages"),
                "next_page": payload.get("next_page"),
            }
        )
        for row in rows:
            members.append((page_num, row))

    snapshot_date_str = sorted(snapshot_dates)[0] if snapshot_dates else "2026-12-23"
    snapshot_date = date.fromisoformat(snapshot_date_str)

    # Schema keys and types
    key_sets = Counter(tuple(sorted(m.keys())) for _, m in members)
    field_types: dict[str, dict[str, int]] = {}
    type_counters: dict[str, Counter[str]] = defaultdict(Counter)
    for _, m in members:
        for k, v in m.items():
            type_counters[k][type(v).__name__] += 1
    for k, c in type_counters.items():
        field_types[k] = dict(c)

    # Duplicate member_ids
    ids = [m.get("member_id") for _, m in members]
    id_counts = Counter(ids)
    duplicate_member_ids = {k: v for k, v in id_counts.items() if v > 1}

    # Missing required fields
    missing_required: dict[str, list[str]] = {}
    for field in REQUIRED_MEMBER_FIELDS:
        bad = [
            str(m.get("member_id"))
            for _, m in members
            if m.get(field) is None or m.get(field) == "" or m.get(field) == []
        ]
        if bad:
            missing_required[field] = bad

    # Phone anomalies (no raw phone numbers exposed in report)
    invalid_phones = []
    for page_num, m in members:
        issue = _classify_phone(m.get("phone"))
        if issue is not None:
            raw_val = m.get("phone")
            digits_len = len(re.sub(r"\D", "", raw_val)) if isinstance(raw_val, str) else 0
            invalid_phones.append(
                {
                    "member_id": m.get("member_id"),
                    "page": page_num,
                    "issue": issue,
                    "raw_length": len(raw_val) if isinstance(raw_val, str) else None,
                    "digit_count": digits_len,
                }
            )

    # Timestamp checks
    tz_offsets: Counter[str] = Counter()
    invalid_timestamps = []
    after_snapshot_timestamps = []
    utc_ts_by_id: dict[str, str] = {}
    for page_num, m in members:
        ts = m.get("last_contact_at")
        if ts is None:
            tz_offsets["null"] += 1
            continue
        try:
            dt = _parse_iso_ts(ts)
            dt_utc = dt.astimezone(timezone.utc)
            utc_ts_by_id[m["member_id"]] = dt_utc.isoformat()
            if ts.endswith("Z"):
                tz_offsets["UTC (Z)"] += 1
            else:
                tz_offsets[str(dt.utcoffset())] += 1
            if dt_utc.date() > snapshot_date:
                after_snapshot_timestamps.append(
                    {
                        "member_id": m.get("member_id"),
                        "page": page_num,
                        "last_contact_at": ts,
                        "days_after_snapshot": (dt_utc.date() - snapshot_date).days,
                    }
                )
        except ValueError as exc:
            invalid_timestamps.append({"member_id": m.get("member_id"), "page": page_num, "error": str(exc)})

    at_outcome_mismatches = [
        m.get("member_id")
        for _, m in members
        if (m.get("last_contact_at") is None) != (m.get("last_contact_outcome") is None)
    ]

    # Near-duplicate detection (PII-safe: only member_ids and structural match reasons)
    dup_by_phone_ts_birth_risk: dict[tuple[Any, ...], list[str]] = defaultdict(list)
    dup_by_birth_risk_gaps: dict[tuple[Any, ...], list[str]] = defaultdict(list)
    for _, m in members:
        mid = m["member_id"]
        utc_ts = utc_ts_by_id.get(mid)
        if utc_ts is not None:
            key1 = (m.get("last_name"), m.get("birth_year"), m.get("phone"), utc_ts)
            dup_by_phone_ts_birth_risk[key1].append(mid)
        key2 = (m.get("last_name"), m.get("birth_year"), m.get("phone"), tuple(sorted(m.get("open_gaps", []))))
        dup_by_birth_risk_gaps[key2].append(mid)

    probable_duplicate_pairs = [
        {"member_ids": grp, "match_basis": "same last_name + birth_year + phone + UTC last_contact_at"}
        for grp in dup_by_phone_ts_birth_risk.values()
        if len(grp) > 1
    ]
    possible_related_pairs = [
        {"member_ids": grp, "match_basis": "same last_name + birth_year + phone + open_gaps"}
        for grp in dup_by_birth_risk_gaps.values()
        if len(grp) > 1
    ]

    # Claims validation
    id_set = set(ids)
    claims_report = []
    unknown_claim_members = []
    for c in claims:
        mid = c.get("member_id")
        in_members = mid in id_set
        if not in_members:
            unknown_claim_members.append(mid)
        mem = next((m for _, m in members if m.get("member_id") == mid), None)
        claims_report.append(
            {
                "member_id": mid,
                "code": c.get("code"),
                "service_date": c.get("service_date"),
                "received_date": c.get("received_date"),
                "note": c.get("note"),
                "in_members": in_members,
                "member_open_gaps": mem.get("open_gaps") if mem else None,
            }
        )

    # Distributions
    contact_prefs_combos = Counter(
        tuple(sorted((k, v) for k, v in (m.get("contact_prefs") or {}).items())) for _, m in members
    )
    do_not_contact_ids = [
        m["member_id"] for _, m in members if isinstance(m.get("contact_prefs"), dict) and m["contact_prefs"].get("do_not_contact") is True
    ]
    phone_pref_false_ids = [
        m["member_id"] for _, m in members if isinstance(m.get("contact_prefs"), dict) and m["contact_prefs"].get("phone") is False
    ]
    deceased_ids = [m["member_id"] for _, m in members if m.get("deceased_date") is not None]

    # Missing/unknown consent checks
    consent_issues = [
        m["member_id"]
        for _, m in members
        if not isinstance(m.get("contact_prefs"), dict)
        or not isinstance(m["contact_prefs"].get("do_not_contact"), bool)
        or not isinstance(m["contact_prefs"].get("phone"), bool)
    ]

    return {
        "files": file_status,
        "snapshot_dates": sorted(snapshot_dates),
        "metadata_endpoints": metadata.get("endpoints", []),
        "metadata_pagination": metadata.get("pagination", {}),
        "metadata_rate_limit": metadata.get("rate_limit"),
        "page_counts": page_counts,
        "page_metadata": page_metadata,
        "total_input_member_records": len(members),
        "unique_member_ids": len(id_counts),
        "exact_duplicate_member_ids": duplicate_member_ids,
        "total_claims": len(claims),
        "claims_unknown_members": unknown_claim_members,
        "claims_details": claims_report,
        "member_key_set_count": len(key_sets),
        "member_schema_fields": list(next(iter(key_sets.keys()))),
        "field_types": field_types,
        "missing_required_fields": missing_required,
        "invalid_phones": invalid_phones,
        "timestamp_offsets": dict(tz_offsets),
        "invalid_timestamps": invalid_timestamps,
        "after_snapshot_timestamps": after_snapshot_timestamps,
        "at_outcome_mismatches": at_outcome_mismatches,
        "probable_duplicate_pairs": probable_duplicate_pairs,
        "possible_related_pairs": possible_related_pairs,
        "sex_distribution": dict(Counter(m.get("sex") for _, m in members)),
        "birth_year_range": [min(m["birth_year"] for _, m in members), max(m["birth_year"] for _, m in members)],
        "preferred_language_distribution": dict(Counter(m.get("preferred_language") for _, m in members)),
        "care_manager_distribution": dict(Counter(m.get("care_manager") for _, m in members)),
        "risk_score_range": [min(m["risk_score"] for _, m in members), max(m["risk_score"] for _, m in members)],
        "open_gaps_combination_counts": {str(k): v for k, v in Counter(tuple(sorted(m["open_gaps"])) for _, m in members).items()},
        "open_gaps_length_counts": dict(Counter(len(m["open_gaps"]) for _, m in members)),
        "last_contact_outcome_counts": dict(Counter(m.get("last_contact_outcome") for _, m in members)),
        "contact_prefs_combinations": {str(k): v for k, v in contact_prefs_combos.items()},
        "do_not_contact_count": len(do_not_contact_ids),
        "do_not_contact_member_ids": do_not_contact_ids,
        "phone_pref_false_member_ids": phone_pref_false_ids,
        "deceased_member_ids": deceased_ids,
        "consent_issues_member_ids": consent_issues,
        "rejected_or_quarantined_count": 0,
        "flagged_for_review_notes": "Source records are preserved verbatim without silent repair; invalid phone formats and post-snapshot timestamps are flagged.",
    }


if __name__ == "__main__":
    report = analyze_directory(Path("data"))
    print(json.dumps(report, indent=2, ensure_ascii=False))
