"""Pure data validation, canonical hashing, and timestamp/phone classification."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

PHONE_PATTERN = re.compile(r"^\(\d{3}\) \d{3}-\d{4}$")
PHONE_PATTERN_DASH = re.compile(r"^\d{3}-\d{3}-\d{4}$")
PLACEHOLDER_PHONES = frozenset({"N/A", "NA", "NONE", "UNKNOWN", "NULL", "-"})
ALLOWED_OUTCOMES = frozenset({"reached", "voicemail", "no_answer", "wrong_number"})
V2_OUTCOME_MAP: dict[str, str] = {
    "reached": "reached",
    "voicemail": "voicemail",
    "left_voicemail": "voicemail",
    "no_answer": "no_answer",
    "wrong_number": "wrong_number",
}
ALLOWED_SEX = frozenset({"F", "M", "X", "U", "O"})
ALLOWED_V2_CONSENT = frozenset({"granted", "revoked"})

REQUIRED_MEMBER_FIELDS = (
    "member_id",
    "first_name",
    "last_name",
    "care_manager",
    "risk_score",
    "open_gaps",
)


def classify_phone(value: Any) -> tuple[bool, str | None]:
    """Validate phone format without mutating/repairing the source string."""
    if value is None:
        return False, "null"
    if not isinstance(value, str):
        return False, "non_string"
    stripped = value.strip()
    if stripped == "":
        return False, "empty"
    if stripped.upper() in PLACEHOLDER_PHONES:
        return False, "placeholder_text"
    digits = re.sub(r"\D", "", stripped)
    if digits and set(digits) == {"0"}:
        return False, "all_zeros"
    if not (PHONE_PATTERN.match(value) or PHONE_PATTERN_DASH.match(value)):
        return False, "malformed_format"
    return True, None


def normalize_v2_outcome(value: Any) -> tuple[str | None, str | None]:
    """Map Atlasyn v2 outcome codes to canonical v1 outcome names without discarding unknowns."""
    if value is None:
        return None, None
    if not isinstance(value, str) or not value.strip():
        return None, "invalid_outcome_value"
    key = value.strip().lower()
    if key in V2_OUTCOME_MAP:
        return V2_OUTCOME_MAP[key], None
    return value.strip(), "unknown_outcome_value"


def parse_iso_timestamp_utc(value: Any) -> tuple[datetime | None, str | None]:
    """Parse ISO-8601 timestamp (including Z and numeric offsets) into UTC datetime."""
    if value is None:
        return None, None
    if not isinstance(value, str) or not value.strip():
        return None, "invalid_timestamp_type"
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc), None
    except ValueError:
        return None, "invalid_timestamp_format"


def parse_iso_date(value: Any) -> tuple[date | None, str | None]:
    if value is None:
        return None, None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value, None
    if not isinstance(value, str) or not value.strip():
        return None, "invalid_date"
    try:
        return date.fromisoformat(value.strip()), None
    except ValueError:
        return None, "invalid_date"


def parse_risk_score(value: Any) -> tuple[Decimal | None, str | None]:
    if isinstance(value, bool) or value is None:
        return None, "invalid_risk_score"
    try:
        dec = Decimal(str(value)).quantize(Decimal("0.0001"))
    except (InvalidOperation, ValueError):
        return None, "invalid_risk_score"
    if dec < 0:
        return None, "negative_risk_score"
    return dec, None


def compute_canonical_hash(payload: dict[str, Any]) -> str:
    """Compute deterministic SHA-256 hash for exact idempotent change detection."""
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()
