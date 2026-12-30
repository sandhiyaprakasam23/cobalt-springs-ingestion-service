"""Structured JSON logging with strict PII and secret redaction."""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from typing import Any

# Fields that must never appear in logs (member identifiers, contact details, secrets).
SENSITIVE_KEYS = frozenset(
    {
        "first_name",
        "last_name",
        "name",
        "phone",
        "phone_raw",
        "authorization",
        "token",
        "api_bearer_token",
        "bearer_token",
        "password",
        "secret",
        "notes",
        "raw_payload",
        "contact_prefs",
        "contact_prefs_raw",
    }
)

_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._\-+/=]+", re.IGNORECASE)
_PHONE_RE = re.compile(r"\(?\d{3}\)?[\s.\-]?\d{3}[\s.\-]?\d{4}")


def sanitize_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            k: "[REDACTED]" if k.lower() in SENSITIVE_KEYS else sanitize_value(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [sanitize_value(item) for item in value]
    if isinstance(value, str):
        redacted = _BEARER_RE.sub(r"\1[REDACTED]", value)
        redacted = _PHONE_RE.sub("[REDACTED_PHONE]", redacted)
        return redacted
    return value


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": sanitize_value(record.getMessage()),
        }
        extra_fields = getattr(record, "safe_fields", None)
        if isinstance(extra_fields, dict):
            payload.update(sanitize_value(extra_fields))
        if record.exc_info:
            payload["exception_type"] = record.exc_info[0].__name__ if record.exc_info[0] else "Exception"
        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO") -> None:
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    root.handlers.clear()
    root.addHandler(handler)
    # Silence noisy uvicorn access query strings if needed
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
