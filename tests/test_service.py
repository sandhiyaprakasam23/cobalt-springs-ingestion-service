"""Comprehensive end-to-end and unit tests for Cobalt Springs Ingestion Service."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from urllib.parse import quote

from fastapi.testclient import TestClient

from app.config import Settings
from app.core.eligibility import evaluate_contact_eligibility
from app.core.logging import JsonFormatter
from app.database import get_session_factory
from app.main import create_app
from app.models import Member
from tests.conftest import TENANT_A, TENANT_B, TOKEN_A


def _ingest(client: TestClient, headers: dict[str, str], tenant_id: str = TENANT_A, data_dir: str | None = None):
    body = {"data_dir": data_dir} if data_dir else None
    return client.post(f"/api/v1/tenants/{tenant_id}/ingest", headers=headers, json=body)


def _write_synthetic_dataset(
    base_dir: Path,
    members: list[dict],
    claims: list[dict] | None = None,
    snapshot_date: str = "2026-12-23",
) -> Path:
    base_dir.mkdir(parents=True, exist_ok=True)
    (base_dir / "metadata.json").write_text(json.dumps({"api_version": "v1"}), encoding="utf-8")
    (base_dir / "members_page_1.json").write_text(
        json.dumps(
            {
                "snapshot_date": snapshot_date,
                "page": 1,
                "page_size": 25,
                "total_pages": 1,
                "next_page": None,
                "data": members,
            }
        ),
        encoding="utf-8",
    )
    (base_dir / "recent_claims.json").write_text(
        json.dumps({"data": claims or []}), encoding="utf-8"
    )
    return base_dir


def test_health_and_readiness(client: TestClient):
    h = client.get("/health")
    assert h.status_code == 200
    assert h.json()["status"] == "ok"

    r = client.get("/ready")
    assert r.status_code == 200
    assert r.json() == {"status": "ready", "database": "connected", "detail": None}


def test_ingestion_real_dataset_and_idempotency(client: TestClient, auth_headers_a: dict[str, str]):
    # First run against actual 7 source JSON files
    res1 = _ingest(client, auth_headers_a)
    assert res1.status_code == 200, res1.text
    run1 = res1.json()
    assert run1["total_member_records"] == 115
    assert run1["inserted_count"] == 115
    assert run1["updated_count"] == 0
    assert run1["unchanged_count"] == 0
    assert run1["rejected_count"] == 0
    assert run1["duplicate_count"] == 0
    assert run1["total_claim_records"] == 4
    assert run1["claims_inserted_count"] == 4
    assert run1["claims_rejected_count"] == 0
    assert run1["status"] == "completed_with_warnings"
    assert len(run1["validation_summary"]["invalid_phone_member_ids"]) == 5
    assert len(run1["validation_summary"]["post_snapshot_timestamp_member_ids"]) == 2
    assert len(run1["validation_summary"]["probable_duplicate_pairs"]) == 3

    # Record a contact outcome before re-ingesting
    member_id = "SYN-M-717449"
    o_res = client.post(
        f"/api/v1/tenants/{TENANT_A}/members/{member_id}/outcomes",
        headers=auth_headers_a,
        json={"outcome": "voicemail", "recorded_by": "Gomez L."},
    )
    assert o_res.status_code == 201, o_res.text

    # Capture updated_at before second ingest
    d1 = client.get(f"/api/v1/tenants/{TENANT_A}/members/{member_id}", headers=auth_headers_a).json()

    # Second identical ingest MUST be idempotent and preserve outcomes
    res2 = _ingest(client, auth_headers_a)
    assert res2.status_code == 200
    run2 = res2.json()
    assert run2["inserted_count"] == 0
    assert run2["updated_count"] == 0
    assert run2["unchanged_count"] == 115
    assert run2["claims_inserted_count"] == 0
    assert run2["claims_unchanged_count"] == 4

    d2 = client.get(f"/api/v1/tenants/{TENANT_A}/members/{member_id}", headers=auth_headers_a).json()
    assert d2["updated_at"] == d1["updated_at"]
    assert len(d2["contact_outcomes"]) == 1
    assert d2["contact_outcomes"][0]["outcome"] == "voicemail"

    # Total member count remains exactly 115 (no duplicates)
    listing = client.get(f"/api/v1/tenants/{TENANT_A}/members?page=1&page_size=25", headers=auth_headers_a).json()
    assert listing["total"] == 115


def test_source_data_preserved_without_silent_repair(client: TestClient, auth_headers_a: dict[str, str]):
    _ingest(client, auth_headers_a)
    # Invalid phone preserved verbatim and flagged
    cases = {
        "SYN-M-026921": ("000-000-0000", "all_zeros"),
        "SYN-M-816323": ("N/A", "placeholder_text"),
        "SYN-M-860906": ("5550100", "malformed_format"),
        "SYN-M-322042": ("", "empty"),
        "SYN-M-657602": ("(404) 555-01", "malformed_format"),
    }
    for mid, (expected_raw, expected_issue) in cases.items():
        data = client.get(f"/api/v1/tenants/{TENANT_A}/members/{mid}", headers=auth_headers_a).json()
        assert data["phone_raw"] == expected_raw
        assert data["phone_valid"] is False
        assert data["phone_issue"] == expected_issue

    # Post-snapshot timestamp flagged
    post = client.get(f"/api/v1/tenants/{TENANT_A}/members/SYN-M-774874", headers=auth_headers_a).json()
    assert post["timestamp_after_snapshot"] is True
    assert "timestamp_after_snapshot" in post["data_quality_flags"]

    # Informational claim present & does NOT silently close care gaps
    claimed = client.get(f"/api/v1/tenants/{TENANT_A}/members/SYN-M-651396", headers=auth_headers_a).json()
    assert len(claimed["claims"]) == 1
    assert claimed["claims"][0]["code"] == "A1C-LAB"
    assert sorted(claimed["open_gaps"]) == ["CBP", "GSD"]


def test_tenant_isolation_and_auth(
    client: TestClient,
    auth_headers_a: dict[str, str],
    auth_headers_b: dict[str, str],
):
    _ingest(client, auth_headers_a)

    # Missing token -> 401
    assert client.get(f"/api/v1/tenants/{TENANT_A}/members").status_code == 401
    # Invalid token -> 401
    assert client.get(
        f"/api/v1/tenants/{TENANT_A}/members",
        headers={"Authorization": "Bearer wrong-token"},
    ).status_code == 401
    # Tenant B token cannot access Tenant A -> 403
    assert client.get(f"/api/v1/tenants/{TENANT_A}/members", headers=auth_headers_b).status_code == 403
    assert _ingest(client, auth_headers_b, tenant_id=TENANT_A).status_code == 403

    # Tenant B accessing its own namespace sees 0 members
    res_b = client.get(f"/api/v1/tenants/{TENANT_B}/members", headers=auth_headers_b)
    assert res_b.status_code == 200
    assert res_b.json()["total"] == 0
    # Tenant B cannot read Tenant A member by ID
    assert client.get(f"/api/v1/tenants/{TENANT_B}/members/SYN-M-717449", headers=auth_headers_b).status_code == 404


def test_member_lookup_filtering_search_and_pagination(client: TestClient, auth_headers_a: dict[str, str]):
    _ingest(client, auth_headers_a)

    # Pagination & stable ordering
    p1 = client.get(f"/api/v1/tenants/{TENANT_A}/members?page=1&page_size=25", headers=auth_headers_a).json()
    p5 = client.get(f"/api/v1/tenants/{TENANT_A}/members?page=5&page_size=25", headers=auth_headers_a).json()
    assert p1["total"] == 115
    assert p1["total_pages"] == 5
    assert len(p1["items"]) == 25
    assert len(p5["items"]) == 15
    ids_p1 = [item["member_id"] for item in p1["items"]]
    assert ids_p1 == sorted(ids_p1)

    # No names/phones leaked on list endpoint
    assert "first_name" not in p1["items"][0]
    assert "phone_raw" not in p1["items"][0]

    # Care-manager filter (including UTF-8 Engström K.)
    cm_res = client.get(
        f"/api/v1/tenants/{TENANT_A}/members",
        params={"care_manager": "Engström K.", "page_size": 50},
        headers=auth_headers_a,
    ).json()
    assert cm_res["total"] == 20
    assert all(m["care_manager"] == "Engström K." for m in cm_res["items"])

    # Search by member_id
    s_res = client.get(
        f"/api/v1/tenants/{TENANT_A}/members",
        params={"search": "717449"},
        headers=auth_headers_a,
    ).json()
    assert s_res["total"] == 1
    assert s_res["items"][0]["member_id"] == "SYN-M-717449"

    # Missing member -> 404
    assert client.get(f"/api/v1/tenants/{TENANT_A}/members/SYN-M-DOESNOTEXIST", headers=auth_headers_a).status_code == 404


def test_worklist_priority_and_no_cbp_gsd_preference(
    client: TestClient,
    auth_headers_a: dict[str, str],
    tmp_path: Path,
):
    dataset = _write_synthetic_dataset(
        tmp_path / "worklist_ds",
        members=[
            {
                "member_id": "M-1-GSD-HIGH",
                "first_name": "A", "last_name": "B", "sex": "F", "birth_year": 1960,
                "preferred_language": "en", "phone": "(404) 555-0101",
                "care_manager": "Nurse A", "risk_score": 3.5, "open_gaps": ["GSD"],
                "last_contact_at": None, "last_contact_outcome": None,
                "contact_prefs": {"phone": True, "sms": False, "do_not_contact": False},
                "deceased_date": None,
            },
            {
                "member_id": "M-1-CBP-TIE-B",
                "first_name": "C", "last_name": "D", "sex": "F", "birth_year": 1960,
                "preferred_language": "en", "phone": "(404) 555-0102",
                "care_manager": "Nurse A", "risk_score": 3.5, "open_gaps": ["CBP"],
                "last_contact_at": None, "last_contact_outcome": None,
                "contact_prefs": {"phone": True, "sms": False, "do_not_contact": False},
                "deceased_date": None,
            },
            {
                "member_id": "M-1-CBP-TIE-A",
                "first_name": "E", "last_name": "F", "sex": "F", "birth_year": 1960,
                "preferred_language": "en", "phone": "(404) 555-0103",
                "care_manager": "Nurse A", "risk_score": 3.5, "open_gaps": ["CBP"],
                "last_contact_at": None, "last_contact_outcome": None,
                "contact_prefs": {"phone": True, "sms": False, "do_not_contact": False},
                "deceased_date": None,
            },
            {
                "member_id": "M-2-LOWRISK",
                "first_name": "G", "last_name": "H", "sex": "M", "birth_year": 1965,
                "preferred_language": "en", "phone": "(404) 555-0104",
                "care_manager": "Nurse A", "risk_score": 1.1, "open_gaps": ["CBP", "GSD"],
                "last_contact_at": None, "last_contact_outcome": None,
                "contact_prefs": {"phone": True, "sms": False, "do_not_contact": True},
                "deceased_date": None,
            },
            {
                "member_id": "M-2-HIGHRISK",
                "first_name": "I", "last_name": "J", "sex": "M", "birth_year": 1965,
                "preferred_language": "en", "phone": "(404) 555-0105",
                "care_manager": "Nurse A", "risk_score": 2.9, "open_gaps": ["GSD", "CBP"],
                "last_contact_at": None, "last_contact_outcome": None,
                "contact_prefs": {"phone": True, "sms": False, "do_not_contact": False},
                "deceased_date": None,
            },
        ],
    )
    assert _ingest(client, auth_headers_a, data_dir=str(dataset)).status_code == 200

    wl = client.get(
        f"/api/v1/tenants/{TENANT_A}/worklist/{quote('Nurse A')}",
        headers=auth_headers_a,
    ).json()
    assert wl["total_members"] == 5
    assert wl["callable_count"] == 4
    assert wl["non_callable_count"] == 1
    assert [item["member_id"] for item in wl["items"]] == [
        "M-2-HIGHRISK",
        "M-2-LOWRISK",
        "M-1-CBP-TIE-A",
        "M-1-CBP-TIE-B",
        "M-1-GSD-HIGH",
    ]

    # callable_only excludes DNC member
    wl_callable = client.get(
        f"/api/v1/tenants/{TENANT_A}/worklist/{quote('Nurse A')}?callable_only=true",
        headers=auth_headers_a,
    ).json()
    assert [i["member_id"] for i in wl_callable["items"]] == [
        "M-2-HIGHRISK",
        "M-1-CBP-TIE-A",
        "M-1-CBP-TIE-B",
        "M-1-GSD-HIGH",
    ]

    # Also verify real UTF-8 care manager Engström K. worklist
    _ingest(client, auth_headers_a)
    real_wl = client.get(
        f"/api/v1/tenants/{TENANT_A}/worklist/{quote('Engström K.')}",
        headers=auth_headers_a,
    ).json()
    assert real_wl["total_members"] == 20
    keys = [(-i["open_gap_count"], -i["risk_score"], i["member_id"]) for i in real_wl["items"]]
    assert keys == sorted(keys)


def test_contact_eligibility_rules_and_outcome_blocking(
    client: TestClient,
    auth_headers_a: dict[str, str],
    tmp_path: Path,
):
    dataset = _write_synthetic_dataset(
        tmp_path / "elig_ds",
        members=[
            {
                "member_id": "M-OK",
                "first_name": "Ok", "last_name": "User", "sex": "F", "birth_year": 1960,
                "preferred_language": "en", "phone": "(404) 555-0101",
                "care_manager": "CM", "risk_score": 2.0, "open_gaps": ["CBP"],
                "contact_prefs": {"phone": True, "sms": False, "do_not_contact": False},
                "deceased_date": None,
            },
            {
                "member_id": "M-DNC-PHONE-TRUE",
                "first_name": "Opt", "last_name": "Out", "sex": "F", "birth_year": 1960,
                "preferred_language": "en", "phone": "(404) 555-0102",
                "care_manager": "CM", "risk_score": 2.0, "open_gaps": ["CBP"],
                "contact_prefs": {"phone": True, "sms": True, "do_not_contact": True},
                "deceased_date": None,
            },
            {
                "member_id": "M-DECEASED",
                "first_name": "Dec", "last_name": "Eased", "sex": "M", "birth_year": 1945,
                "preferred_language": "en", "phone": "(404) 555-0103",
                "care_manager": "CM", "risk_score": 2.0, "open_gaps": ["CBP"],
                "contact_prefs": {"phone": True, "sms": False, "do_not_contact": False},
                "deceased_date": "2026-10-01",
            },
            {
                "member_id": "M-NO-CONSENT",
                "first_name": "No", "last_name": "Consent", "sex": "F", "birth_year": 1970,
                "preferred_language": "en", "phone": "(404) 555-0104",
                "care_manager": "CM", "risk_score": 2.0, "open_gaps": ["GSD"],
                "contact_prefs": None,
                "deceased_date": None,
            },
            {
                "member_id": "M-MALFORMED-CONSENT",
                "first_name": "Bad", "last_name": "Consent", "sex": "F", "birth_year": 1970,
                "preferred_language": "en", "phone": "(404) 555-0105",
                "care_manager": "CM", "risk_score": 2.0, "open_gaps": ["GSD"],
                "contact_prefs": {"phone": "yes", "do_not_contact": "no"},
                "deceased_date": None,
            },
        ],
    )
    _ingest(client, auth_headers_a, data_dir=str(dataset))

    # Callable member allows multiple appended outcomes (history preserved)
    r1 = client.post(
        f"/api/v1/tenants/{TENANT_A}/members/M-OK/outcomes",
        headers=auth_headers_a,
        json={"outcome": "no_answer"},
    )
    r2 = client.post(
        f"/api/v1/tenants/{TENANT_A}/members/M-OK/outcomes",
        headers=auth_headers_a,
        json={"outcome": "reached", "notes": "Scheduled lab visit"},
    )
    assert r1.status_code == 201 and r2.status_code == 201
    detail = client.get(f"/api/v1/tenants/{TENANT_A}/members/M-OK", headers=auth_headers_a).json()
    assert len(detail["contact_outcomes"]) == 2
    assert {o["outcome"] for o in detail["contact_outcomes"]} == {"no_answer", "reached"}

    # Invalid outcome rejected by validation
    bad_o = client.post(
        f"/api/v1/tenants/{TENANT_A}/members/M-OK/outcomes",
        headers=auth_headers_a,
        json={"outcome": "invalid_enum"},
    )
    assert bad_o.status_code == 422

    # Blocked members MUST be rejected with clear reason
    for mid, expected_reason in [
        ("M-DNC-PHONE-TRUE", "do_not_contact"),
        ("M-DECEASED", "deceased"),
        ("M-NO-CONSENT", "missing_or_malformed_consent"),
        ("M-MALFORMED-CONSENT", "missing_or_malformed_consent"),
    ]:
        res = client.post(
            f"/api/v1/tenants/{TENANT_A}/members/{mid}/outcomes",
            headers=auth_headers_a,
            json={"outcome": "reached"},
        )
        assert res.status_code == 422
        assert expected_reason in res.json()["detail"]["reasons"]

    # Unit check on helper
    assert evaluate_contact_eligibility(deceased_date=None, contact_prefs_raw={}).is_callable is False


def test_outcomes_persist_across_restart(test_settings: Settings, client: TestClient, auth_headers_a: dict[str, str]):
    _ingest(client, auth_headers_a)
    res = client.post(
        f"/api/v1/tenants/{TENANT_A}/members/SYN-M-717449/outcomes",
        headers=auth_headers_a,
        json={"outcome": "reached"},
    )
    assert res.status_code == 201

    # Simulate application restart with a fresh FastAPI instance pointing to same DB URL
    restarted_app = create_app(settings=test_settings)
    with TestClient(restarted_app) as new_client:
        detail = new_client.get(
            f"/api/v1/tenants/{TENANT_A}/members/SYN-M-717449",
            headers=auth_headers_a,
        ).json()
        assert len(detail["contact_outcomes"]) == 1
        assert detail["contact_outcomes"][0]["outcome"] == "reached"


def test_invalid_records_duplicates_and_unknown_claim_handling(
    client: TestClient,
    auth_headers_a: dict[str, str],
    tmp_path: Path,
):
    dataset = _write_synthetic_dataset(
        tmp_path / "dirty_ds",
        members=[
            {
                "member_id": "M-VALID",
                "first_name": "Good", "last_name": "One", "sex": "F", "birth_year": 1970,
                "preferred_language": "en", "phone": "(404) 555-0199",
                "care_manager": "CM", "risk_score": 1.5, "open_gaps": ["CBP"],
                "contact_prefs": {"phone": True, "sms": False, "do_not_contact": False},
                "deceased_date": None,
            },
            # Exact duplicate ID in same batch
            {
                "member_id": "M-VALID",
                "first_name": "Good", "last_name": "One", "sex": "F", "birth_year": 1970,
                "preferred_language": "en", "phone": "(404) 555-0199",
                "care_manager": "CM", "risk_score": 1.5, "open_gaps": ["CBP"],
                "contact_prefs": {"phone": True, "sms": False, "do_not_contact": False},
                "deceased_date": None,
            },
            # Missing required field -> rejected
            {
                "member_id": "M-MISSING-CM",
                "first_name": "No", "last_name": "Manager", "risk_score": 1.0, "open_gaps": ["GSD"],
            },
        ],
        claims=[
            {
                "member_id": "M-UNKNOWN-999",
                "code": "FLU",
                "service_date": "2026-11-01",
                "received_date": "2026-12-01",
                "note": "informational",
            }
        ],
    )
    run = _ingest(client, auth_headers_a, data_dir=str(dataset)).json()
    assert run["inserted_count"] == 1
    assert run["duplicate_count"] == 1
    assert run["rejected_count"] == 2  # 1 member + 1 claim referencing unknown member
    assert run["claims_rejected_count"] == 1
    assert run["status"] == "completed_with_warnings"

    # Missing directory fails cleanly and records failed run
    fail_res = _ingest(client, auth_headers_a, data_dir=str(tmp_path / "does_not_exist"))
    assert fail_res.status_code == 400


def test_admin_status_html_and_json_contain_no_pii(client: TestClient, auth_headers_a: dict[str, str]):
    _ingest(client, auth_headers_a)

    html_res = client.get("/api/v1/admin/status")
    assert html_res.status_code == 200
    assert "text/html" in html_res.headers["content-type"]
    body = html_res.text
    assert "cobalt-springs" in body
    assert "115" in body
    # Ensure no member names or phone numbers appear on the status page
    assert "Hiroshi" not in body
    assert "Nakashima" not in body
    assert "(404) 555-0150" not in body
    assert TOKEN_A not in body

    json_res = client.get("/api/v1/admin/status?format=json")
    assert json_res.status_code == 200
    payload = json_res.json()
    assert payload["tenant_id"] == TENANT_A
    assert payload["total_members"] == 115
    assert payload["total_claims"] == 4


def test_structured_logging_redacts_pii_and_tokens():
    formatter = JsonFormatter()
    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Attempt with Authorization: Bearer supersecret123 and phone (404) 555-0199",
        args=(),
        exc_info=None,
    )
    record.safe_fields = {"first_name": "Hiroshi", "phone": "(404) 555-0150", "token": "abc", "member_id": "SYN-M-1"}
    output = formatter.format(record)
    assert "supersecret123" not in output
    assert "Hiroshi" not in output
    assert "(404) 555-0150" not in output
    assert "(404) 555-0199" not in output
    assert "SYN-M-1" in output


def test_db_enforces_unique_member_per_tenant(client: TestClient, auth_headers_a: dict[str, str]):
    _ingest(client, auth_headers_a)
    session = get_session_factory()()
    try:
        dup = Member(
            tenant_id=TENANT_A,
            member_id="SYN-M-717449",
            first_name="Dup",
            last_name="Row",
            care_manager="CM",
            risk_score=1.0,
            open_gap_count=0,
            payload_hash="x",
            data_quality_flags=[],
        )
        session.add(dup)
        import pytest
        from sqlalchemy.exc import IntegrityError

        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()
    finally:
        session.close()


def test_ready_returns_503_when_database_unavailable(client: TestClient, monkeypatch):
    from app.api import health as health_mod

    def _boom(_session):
        raise RuntimeError("db down")

    monkeypatch.setattr(health_mod, "check_database_connectivity", _boom)
    res = client.get("/ready")
    assert res.status_code == 503
    payload = res.json()
    assert payload["status"] == "not_ready"
    assert payload["database"] == "disconnected"
    assert "RuntimeError" in payload["detail"]


def test_member_update_on_reingest_preserves_outcomes(
    client: TestClient,
    auth_headers_a: dict[str, str],
    tmp_path: Path,
):
    base_member = {
        "member_id": "M-UPD-1",
        "first_name": "Ada", "last_name": "Lovelace", "sex": "F", "birth_year": 1970,
        "preferred_language": "en", "phone": "(404) 555-0100",
        "care_manager": "CM", "risk_score": 2.0, "open_gaps": ["CBP", "GSD"],
        "contact_prefs": {"phone": True, "sms": False, "do_not_contact": False},
        "deceased_date": None,
    }
    ds1 = _write_synthetic_dataset(tmp_path / "upd_v1", [base_member])
    r1 = _ingest(client, auth_headers_a, data_dir=str(ds1)).json()
    assert r1["inserted_count"] == 1

    # Record outcome prior to member update
    o = client.post(
        f"/api/v1/tenants/{TENANT_A}/members/M-UPD-1/outcomes",
        headers=auth_headers_a,
        json={"outcome": "voicemail"},
    )
    assert o.status_code == 201

    # Updated snapshot changes risk_score & drops GSD gap
    updated_member = {**base_member, "risk_score": 3.4, "open_gaps": ["CBP"]}
    ds2 = _write_synthetic_dataset(tmp_path / "upd_v2", [updated_member])
    r2 = _ingest(client, auth_headers_a, data_dir=str(ds2)).json()
    assert r2["inserted_count"] == 0
    assert r2["updated_count"] == 1
    assert r2["unchanged_count"] == 0

    detail = client.get(f"/api/v1/tenants/{TENANT_A}/members/M-UPD-1", headers=auth_headers_a).json()
    assert detail["risk_score"] == 3.4
    assert detail["open_gaps"] == ["CBP"]
    assert detail["open_gap_count"] == 1
    assert len(detail["contact_outcomes"]) == 1
    assert detail["contact_outcomes"][0]["outcome"] == "voicemail"


def test_phone_consent_false_and_combined_ineligibility_reasons(
    client: TestClient,
    auth_headers_a: dict[str, str],
    tmp_path: Path,
):
    ds = _write_synthetic_dataset(
        tmp_path / "consent_edge",
        members=[
            {
                "member_id": "M-PHONE-FALSE",
                "first_name": "P", "last_name": "F", "sex": "F", "birth_year": 1965,
                "preferred_language": "en", "phone": "(404) 555-0111",
                "care_manager": "CM", "risk_score": 1.0, "open_gaps": ["CBP"],
                "contact_prefs": {"phone": False, "sms": True, "do_not_contact": False},
                "deceased_date": None,
            },
            {
                "member_id": "M-PARTIAL-CONSENT",
                "first_name": "P", "last_name": "C", "sex": "F", "birth_year": 1965,
                "preferred_language": "en", "phone": "(404) 555-0112",
                "care_manager": "CM", "risk_score": 1.0, "open_gaps": ["CBP"],
                "contact_prefs": {"phone": True},  # missing do_not_contact
                "deceased_date": None,
            },
            {
                "member_id": "M-DNC-AND-DEC",
                "first_name": "D", "last_name": "D", "sex": "M", "birth_year": 1950,
                "preferred_language": "en", "phone": "(404) 555-0113",
                "care_manager": "CM", "risk_score": 1.0, "open_gaps": ["GSD"],
                "contact_prefs": {"phone": True, "sms": False, "do_not_contact": True},
                "deceased_date": "2026-11-15",
            },
        ],
    )
    _ingest(client, auth_headers_a, data_dir=str(ds))

    r_pf = client.post(
        f"/api/v1/tenants/{TENANT_A}/members/M-PHONE-FALSE/outcomes",
        headers=auth_headers_a,
        json={"outcome": "no_answer"},
    )
    assert r_pf.status_code == 422
    assert "phone_consent_false" in r_pf.json()["detail"]["reasons"]

    r_pc = client.post(
        f"/api/v1/tenants/{TENANT_A}/members/M-PARTIAL-CONSENT/outcomes",
        headers=auth_headers_a,
        json={"outcome": "reached"},
    )
    assert r_pc.status_code == 422
    assert "missing_or_malformed_consent" in r_pc.json()["detail"]["reasons"]

    r_both = client.post(
        f"/api/v1/tenants/{TENANT_A}/members/M-DNC-AND-DEC/outcomes",
        headers=auth_headers_a,
        json={"outcome": "voicemail"},
    )
    assert r_both.status_code == 422
    assert set(r_both.json()["detail"]["reasons"]) == {"deceased", "do_not_contact"}


def test_cross_tenant_same_member_id_isolated(
    client: TestClient,
    auth_headers_a: dict[str, str],
    auth_headers_b: dict[str, str],
    tmp_path: Path,
):
    ds_a = _write_synthetic_dataset(
        tmp_path / "t_a",
        [{
            "member_id": "SHARED-001",
            "first_name": "Alpha", "last_name": "Member", "sex": "F", "birth_year": 1970,
            "preferred_language": "en", "phone": "(404) 555-0101",
            "care_manager": "CM A", "risk_score": 1.2, "open_gaps": ["CBP"],
            "contact_prefs": {"phone": True, "sms": False, "do_not_contact": False},
            "deceased_date": None,
        }],
    )
    ds_b = _write_synthetic_dataset(
        tmp_path / "t_b",
        [{
            "member_id": "SHARED-001",
            "first_name": "Beta", "last_name": "Member", "sex": "M", "birth_year": 1980,
            "preferred_language": "es", "phone": "(404) 555-0102",
            "care_manager": "CM B", "risk_score": 4.5, "open_gaps": ["GSD", "CBP"],
            "contact_prefs": {"phone": True, "sms": False, "do_not_contact": True},
            "deceased_date": None,
        }],
    )
    assert _ingest(client, auth_headers_a, tenant_id=TENANT_A, data_dir=str(ds_a)).status_code == 200
    assert _ingest(client, auth_headers_b, tenant_id=TENANT_B, data_dir=str(ds_b)).status_code == 200

    ma = client.get(f"/api/v1/tenants/{TENANT_A}/members/SHARED-001", headers=auth_headers_a).json()
    mb = client.get(f"/api/v1/tenants/{TENANT_B}/members/SHARED-001", headers=auth_headers_b).json()
    assert ma["care_manager"] == "CM A" and ma["is_callable"] is True
    assert mb["care_manager"] == "CM B" and mb["is_callable"] is False

    # Outcome allowed in Tenant A, strictly blocked in Tenant B on same member_id
    assert client.post(
        f"/api/v1/tenants/{TENANT_A}/members/SHARED-001/outcomes",
        headers=auth_headers_a,
        json={"outcome": "reached"},
    ).status_code == 201
    assert client.post(
        f"/api/v1/tenants/{TENANT_B}/members/SHARED-001/outcomes",
        headers=auth_headers_b,
        json={"outcome": "reached"},
    ).status_code == 422


def test_ingest_rejects_arbitrary_data_dir_override_by_default(db_url: str):
    settings = Settings(
        app_env="production",
        database_url=db_url,
        default_tenant_id=TENANT_A,
        data_dir="data",
        auth_required=True,
        api_bearer_token=TOKEN_A,
        allow_ingest_data_dir_override=False,
    )
    from app.database import Base, init_db

    engine = init_db(settings)
    Base.metadata.create_all(bind=engine)
    app = create_app(settings=settings)
    with TestClient(app) as prod_client:
        res = prod_client.post(
            f"/api/v1/tenants/{TENANT_A}/ingest",
            headers={"Authorization": f"Bearer {TOKEN_A}"},
            json={"data_dir": "/etc"},
        )
        assert res.status_code == 403


def test_admin_status_token_enforcement(db_url: str):
    admin_secret = "admin-only-secret-token"
    settings = Settings(
        app_env="production",
        database_url=db_url,
        default_tenant_id=TENANT_A,
        auth_required=True,
        api_bearer_token=TOKEN_A,
        admin_status_token=admin_secret,
    )
    from app.database import Base, init_db

    engine = init_db(settings)
    Base.metadata.create_all(bind=engine)
    app = create_app(settings=settings)
    with TestClient(app) as secured_client:
        assert secured_client.get("/api/v1/admin/status").status_code == 401
        assert secured_client.get(
            "/api/v1/admin/status",
            headers={"Authorization": f"Bearer {TOKEN_A}"},
        ).status_code == 401
        ok = secured_client.get(
            "/api/v1/admin/status?format=json",
            headers={"Authorization": f"Bearer {admin_secret}"},
        )
        assert ok.status_code == 200
        assert ok.json()["ingestion_status"] == "never_run"


def test_timezone_normalization_and_real_dnc_override_count(
    client: TestClient,
    auth_headers_a: dict[str, str],
):
    _ingest(client, auth_headers_a)
    m1 = client.get(f"/api/v1/tenants/{TENANT_A}/members/SYN-M-196281", headers=auth_headers_a).json()
    m2 = client.get(f"/api/v1/tenants/{TENANT_A}/members/SYN-M-919770", headers=auth_headers_a).json()
    assert m1["last_contact_at_raw"] == "2026-12-16T09:17:00-06:00"
    assert m2["last_contact_at_raw"] == "2026-12-16T15:17:00Z"
    assert m1["last_contact_at_utc"] == m2["last_contact_at_utc"]

    # Verify all 8 real DNC members are non-callable even when phone=true
    all_members = client.get(
        f"/api/v1/tenants/{TENANT_A}/members?page=1&page_size=100",
        headers=auth_headers_a,
    ).json()["items"] + client.get(
        f"/api/v1/tenants/{TENANT_A}/members?page=2&page_size=100",
        headers=auth_headers_a,
    ).json()["items"]
    dnc_members = [m for m in all_members if "do_not_contact" in m["ineligibility_reasons"]]
    assert len(dnc_members) == 8
    assert all(m["is_callable"] is False for m in dnc_members)


def test_failed_ingest_records_failed_status_and_postgres_url_normalization(
    client: TestClient,
    auth_headers_a: dict[str, str],
    tmp_path: Path,
):
    # Corrupt JSON causes failure recorded cleanly in ingest_runs and admin status
    bad_dir = tmp_path / "corrupt_ds"
    bad_dir.mkdir()
    (bad_dir / "members_page_1.json").write_text("{not valid json", encoding="utf-8")
    res = _ingest(client, auth_headers_a, data_dir=str(bad_dir))
    assert res.status_code == 422
    status_json = client.get("/api/v1/admin/status?format=json").json()
    assert status_json["ingestion_status"] == "failed"

    # Verify Render postgres:// URL normalization
    assert Settings(database_url="postgres://u:p@h:5432/db").database_url == "postgresql+psycopg2://u:p@h:5432/db"
    assert Settings(database_url="postgresql://u:p@h:5432/db").database_url == "postgresql+psycopg2://u:p@h:5432/db"


def test_postgresql_upsert_sql_compilation():
    from datetime import datetime, timezone
    from decimal import Decimal
    from sqlalchemy.dialects import postgresql
    from app.models import Claim

    now = datetime.now(timezone.utc)
    stmt_m = postgresql.insert(Member).values(
        tenant_id="t1", member_id="m1", first_name="A", last_name="B",
        care_manager="CM", risk_score=Decimal("1.2500"), open_gap_count=1,
        payload_hash="abc", data_quality_flags=[], created_at=now, updated_at=now,
    )
    stmt_m = stmt_m.on_conflict_do_update(
        constraint="uq_members_tenant_member",
        set_={"risk_score": stmt_m.excluded["risk_score"], "updated_at": now},
    )
    assert "ON CONFLICT ON CONSTRAINT uq_members_tenant_member DO UPDATE" in str(
        stmt_m.compile(dialect=postgresql.dialect())
    )

    stmt_c = postgresql.insert(Claim).values(
        tenant_id="t1", member_id="m1", code="FLU",
        service_date=now.date(), received_date=now.date(),
        note="informational", payload_hash="def", created_at=now, updated_at=now,
    )
    stmt_c = stmt_c.on_conflict_do_update(
        constraint="uq_claims_natural_key",
        set_={"note": stmt_c.excluded.note, "updated_at": now},
    )
    assert "ON CONFLICT ON CONSTRAINT uq_claims_natural_key DO UPDATE" in str(
        stmt_c.compile(dialect=postgresql.dialect())
    )
