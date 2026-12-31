"""Tests for Atlasyn v2 ingestion, field-level timestamp merge, sticky opt-out consent, and late v1 safety."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.database import get_session_factory
from app.models import AuditEvent
from tests.conftest import TENANT_A


def _ingest_v1(client: TestClient, headers: dict[str, str], tenant_id: str = TENANT_A):
    return client.post(f"/api/v1/tenants/{tenant_id}/ingest", headers=headers)


def _ingest_v2(
    client: TestClient,
    headers: dict[str, str],
    payload: dict | None = None,
    tenant_id: str = TENANT_A,
):
    body = {"payload": payload} if payload is not None else None
    return client.post(f"/api/v1/tenants/{tenant_id}/ingest/v2", headers=headers, json=body)


_DEFAULT_GAPS = object()


def _make_v2_record(
    member_ref: str,
    source_updated_at: str,
    *,
    given: str | None = "Test",
    family: str | None = "User",
    phone: str | None = "517-555-0100",
    language: str | None = "en",
    care_manager: str | None = "CM Test",
    risk_score: float | str | None = 1.5,
    open_gaps: object = _DEFAULT_GAPS,
    last_contact_at: str | None = None,
    last_contact_outcome: str | None = None,
    deceased_on: str | None = None,
    outreach: str | None = "granted",
) -> dict:
    return {
        "member_ref": member_ref,
        "name": {"given": given, "family": family},
        "telecom": {"phone": phone, "language": language},
        "assignment": {"care_manager": care_manager},
        "risk": {"score": risk_score},
        "quality": {"open_gaps": ["CBP"] if open_gaps is _DEFAULT_GAPS else open_gaps},
        "last_contact": {"at": last_contact_at, "outcome": last_contact_outcome},
        "vital_status": {"deceased_on": deceased_on},
        "consent": {"outreach": outreach},
        "source_updated_at": source_updated_at,
    }


def test_real_v1_then_v2_overlap_merge_and_late_v1_safety(
    client: TestClient,
    auth_headers_a: dict[str, str],
):
    # 1. Ingest v1 (115 members, 4 claims)
    r_v1 = _ingest_v1(client, auth_headers_a)
    assert r_v1.status_code == 200
    assert r_v1.json()["inserted_count"] == 115

    # Log an outcome on SYN-M-535651 before v2 arrives
    o_res = client.post(
        f"/api/v1/tenants/{TENANT_A}/members/SYN-M-535651/outcomes",
        headers=auth_headers_a,
        json={"outcome": "reached", "recorded_by": "Ito M."},
    )
    assert o_res.status_code == 201

    # Capture SYN-M-256663 v1 last_contact values before v2 null arrives
    m256_before = client.get(
        f"/api/v1/tenants/{TENANT_A}/members/SYN-M-256663", headers=auth_headers_a
    ).json()
    m535_before = client.get(
        f"/api/v1/tenants/{TENANT_A}/members/SYN-M-535651", headers=auth_headers_a
    ).json()

    # 2. Ingest real data/members_v2_overlap.json
    r_v2 = _ingest_v2(client, auth_headers_a)
    assert r_v2.status_code == 200, r_v2.text
    v2_data = r_v2.json()
    assert v2_data["feed_version"] == "2"
    assert v2_data["delivery_id"] == "DLV-20261229-0007"
    assert v2_data["total_member_records"] == 5
    assert v2_data["duplicate_count"] == 1  # SYN-M-535651 repeated in delivery
    assert v2_data["inserted_count"] == 1   # SYN-M-900417
    assert v2_data["updated_count"] == 3    # SYN-M-535651, SYN-M-256663, SYN-M-322042
    assert v2_data["rejected_count"] == 0

    # Verify total member count is 116 (no duplicates)
    listing = client.get(
        f"/api/v1/tenants/{TENANT_A}/members?page=1&page_size=25", headers=auth_headers_a
    ).json()
    assert listing["total"] == 116

    # SYN-M-535651: updated from v2, outcome mapped left_voicemail -> voicemail, v1 sex/birth_year/claims/outcomes kept
    m535 = client.get(
        f"/api/v1/tenants/{TENANT_A}/members/SYN-M-535651", headers=auth_headers_a
    ).json()
    assert m535["first_name"] == "Marisol"
    assert m535["last_name"] == "Okafor"
    assert m535["phone_raw"] == "517-555-0142"
    assert m535["phone_valid"] is True
    assert m535["risk_score"] == 2.41
    assert m535["last_contact_outcome"] == "voicemail"
    assert m535["last_contact_at_raw"] == "2026-12-28T15:10:00Z"
    assert m535["sex"] == m535_before["sex"]
    assert m535["birth_year"] == m535_before["birth_year"]
    assert len(m535["claims"]) == 1
    assert len(m535["contact_outcomes"]) == 1
    assert m535["feed_version"] == "2"
    assert m535["is_callable"] is True

    # SYN-M-256663: string risk.score "1.87" parsed, null last_contact PRESERVED v1, consent revoked -> sticky opt-out
    m256 = client.get(
        f"/api/v1/tenants/{TENANT_A}/members/SYN-M-256663", headers=auth_headers_a
    ).json()
    assert m256["risk_score"] == 1.87
    assert m256["open_gaps"] == ["GSD"]
    assert m256["open_gap_count"] == 1
    assert m256["last_contact_at_raw"] == m256_before["last_contact_at_raw"]
    assert m256["last_contact_outcome"] == m256_before["last_contact_outcome"]
    assert m256["consent_outreach"] == "revoked"
    assert m256["consent_opt_out_sticky"] is True
    assert m256["is_callable"] is False

    # Outreach attempt against revoked v2 member MUST be blocked with 422
    blocked = client.post(
        f"/api/v1/tenants/{TENANT_A}/members/SYN-M-256663/outcomes",
        headers=auth_headers_a,
        json={"outcome": "reached"},
    )
    assert blocked.status_code == 422
    assert "sticky_opt_out" in blocked.json()["detail"]["reasons"]

    # SYN-M-322042: previously empty invalid phone repaired by newer v2 delivery
    m322 = client.get(
        f"/api/v1/tenants/{TENANT_A}/members/SYN-M-322042", headers=auth_headers_a
    ).json()
    assert m322["phone_raw"] == "269-555-0107"
    assert m322["phone_valid"] is True
    assert m322["phone_issue"] is None
    assert m322["open_gaps"] == ["CBP"]
    assert m322["care_manager"] == "Farouk S."
    assert m322["risk_score"] == 1.12

    # SYN-M-900417: new v2-only member inserted
    m900 = client.get(
        f"/api/v1/tenants/{TENANT_A}/members/SYN-M-900417", headers=auth_headers_a
    ).json()
    assert m900["first_name"] == "Ines"
    assert m900["sex"] is None
    assert m900["birth_year"] is None
    assert m900["open_gaps"] == ["CBP", "GSD"]
    assert m900["is_callable"] is True

    # 3. Retry exact same v2 delivery_id -> idempotent no-op
    r_retry = _ingest_v2(client, auth_headers_a)
    assert r_retry.status_code == 200
    retry_data = r_retry.json()
    assert retry_data["inserted_count"] == 0
    assert retry_data["updated_count"] == 0
    assert retry_data["validation_summary"]["duplicate_delivery_retry"] is True

    # 4. Late v1 delivery MUST NEVER overwrite v2 values or drop v2-only members
    r_late_v1 = _ingest_v1(client, auth_headers_a)
    assert r_late_v1.status_code == 200
    late_data = r_late_v1.json()
    assert late_data["inserted_count"] == 0
    assert late_data["updated_count"] == 0
    assert late_data["unchanged_count"] == 115

    m535_after = client.get(
        f"/api/v1/tenants/{TENANT_A}/members/SYN-M-535651", headers=auth_headers_a
    ).json()
    assert m535_after["risk_score"] == 2.41
    assert m535_after["phone_raw"] == "517-555-0142"
    assert m535_after["last_contact_outcome"] == "voicemail"
    assert len(m535_after["contact_outcomes"]) == 1

    m322_after = client.get(
        f"/api/v1/tenants/{TENANT_A}/members/SYN-M-322042", headers=auth_headers_a
    ).json()
    assert m322_after["phone_raw"] == "269-555-0107"
    assert m322_after["phone_valid"] is True

    m256_after = client.get(
        f"/api/v1/tenants/{TENANT_A}/members/SYN-M-256663", headers=auth_headers_a
    ).json()
    assert m256_after["consent_opt_out_sticky"] is True
    assert m256_after["is_callable"] is False


def test_sticky_opt_out_cannot_be_lifted_by_v2_granted_and_requires_human_clearance(
    client: TestClient,
    auth_headers_a: dict[str, str],
):
    _ingest_v1(client, auth_headers_a)

    # SYN-M-313672 has do_not_contact=true in v1.
    # Newer v2 claiming outreach="granted" MUST NOT lift opt-out!
    payload = {
        "feed_version": "2",
        "delivery_id": "DLV-STICKY-001",
        "records": [
            _make_v2_record(
                "SYN-M-313672",
                "2026-12-30T10:00:00Z",
                risk_score=1.25,
                outreach="granted",
            )
        ],
    }
    res = _ingest_v2(client, auth_headers_a, payload=payload)
    assert res.status_code == 200
    assert "SYN-M-313672" in res.json()["validation_summary"]["blocked_opt_out_lift_member_ids"]

    m = client.get(f"/api/v1/tenants/{TENANT_A}/members/SYN-M-313672", headers=auth_headers_a).json()
    assert m["risk_score"] == 1.25  # Non-consent newer v2 field DID update!
    assert m["consent_opt_out_sticky"] is True
    assert m["is_callable"] is False

    # Missing explicit confirmation=true rejected with 422
    bad_clear = client.post(
        f"/api/v1/tenants/{TENANT_A}/members/SYN-M-313672/consent/clear-opt-out",
        headers=auth_headers_a,
        json={"authorized_by": "Compliance Officer", "reason": "Member called in", "confirmation": False},
    )
    assert bad_clear.status_code == 422

    # Explicit human-authorized clearance lifts opt-out and writes immutable audit event
    cleared = client.post(
        f"/api/v1/tenants/{TENANT_A}/members/SYN-M-313672/consent/clear-opt-out",
        headers=auth_headers_a,
        json={
            "authorized_by": "Compliance Officer",
            "reason": "Signed verbal re-opt-in captured on ticket #42",
            "confirmation": True,
        },
    )
    assert cleared.status_code == 200, cleared.text
    c_body = cleared.json()
    assert c_body["previous_opt_out_sticky"] is True
    assert c_body["consent_opt_out_sticky"] is False
    assert c_body["is_callable"] is True

    # Audit event exists in DB
    session = get_session_factory()()
    try:
        ev = session.query(AuditEvent).filter_by(event_id=c_body["audit_event_id"]).one()
        assert ev.event_type == "consent.opt_out_cleared"
        assert ev.actor == "Compliance Officer"
    finally:
        session.close()


def test_field_level_timestamp_precedence_and_null_preservation(
    client: TestClient,
    auth_headers_a: dict[str, str],
):
    # Newer v2 record establishes golden values at T2
    p_t2 = {
        "feed_version": "2",
        "delivery_id": "DLV-TS-T2",
        "records": [
            _make_v2_record(
                "SYN-M-TS-1",
                "2026-12-28T12:00:00Z",
                given="NewName",
                risk_score=3.5,
                open_gaps=["CBP", "GSD"],
                last_contact_at="2026-12-28T11:00:00Z",
                last_contact_outcome="reached",
                deceased_on="2026-12-27",
                outreach="granted",
            )
        ],
    }
    assert _ingest_v2(client, auth_headers_a, payload=p_t2).status_code == 200

    # Older v2 record at T1 arrives late -> must NOT overwrite T2 fields!
    p_t1 = {
        "feed_version": "2",
        "delivery_id": "DLV-TS-T1",
        "records": [
            _make_v2_record(
                "SYN-M-TS-1",
                "2026-12-27T12:00:00Z",
                given="OldName",
                risk_score=1.1,
                open_gaps=["CBP"],
                last_contact_at="2026-12-20T09:00:00Z",
                last_contact_outcome="no_answer",
                deceased_on=None,
                outreach="granted",
            )
        ],
    }
    r_t1 = _ingest_v2(client, auth_headers_a, payload=p_t1).json()
    assert r_t1["updated_count"] == 0
    assert r_t1["unchanged_count"] == 1

    # Newer v2 record at T3 with nulls for name/risk/last_contact/deceased_on MUST preserve T2 values!
    p_t3_nulls = {
        "feed_version": "2",
        "delivery_id": "DLV-TS-T3",
        "records": [
            _make_v2_record(
                "SYN-M-TS-1",
                "2026-12-29T12:00:00Z",
                given=None,
                family=None,
                phone=None,
                language=None,
                care_manager=None,
                risk_score=None,
                open_gaps=None,
                last_contact_at=None,
                last_contact_outcome=None,
                deceased_on=None,
                outreach=None,
            )
        ],
    }
    assert _ingest_v2(client, auth_headers_a, payload=p_t3_nulls).status_code == 200

    final = client.get(f"/api/v1/tenants/{TENANT_A}/members/SYN-M-TS-1", headers=auth_headers_a).json()
    assert final["first_name"] == "NewName"
    assert final["risk_score"] == 3.5
    assert final["open_gaps"] == ["CBP", "GSD"]
    assert final["last_contact_outcome"] == "reached"
    assert final["deceased_date"] == "2026-12-27"
    assert final["is_callable"] is False  # deceased preserved!

    # Identical values under a brand-new delivery_id -> idempotent (0 inserted, 0 updated)
    p_same_new_id = {**p_t2, "delivery_id": "DLV-TS-T2-NEWID"}
    r_same = _ingest_v2(client, auth_headers_a, payload=p_same_new_id).json()
    assert r_same["inserted_count"] == 0
    assert r_same["updated_count"] == 0
    assert r_same["unchanged_count"] == 1


def test_late_v1_opt_out_still_restricts_v2_granted_member(
    client: TestClient,
    auth_headers_a: dict[str, str],
):
    # SYN-M-313672 exists in v1 with do_not_contact=true.
    # If v2 arrives FIRST saying granted, and v1 arrives LATE saying do_not_contact=true -> opt-out MUST win!
    payload = {
        "feed_version": "2",
        "delivery_id": "DLV-FIRST-V2",
        "records": [
            _make_v2_record(
                "SYN-M-313672",
                "2026-12-29T00:00:00Z",
                risk_score=2.99,
                phone="517-555-0188",
                outreach="granted",
            )
        ],
    }
    assert _ingest_v2(client, auth_headers_a, payload=payload).status_code == 200
    before = client.get(f"/api/v1/tenants/{TENANT_A}/members/SYN-M-313672", headers=auth_headers_a).json()
    assert before["is_callable"] is True

    # Late v1 arrives: must NOT overwrite risk_score or phone, MUST apply sticky opt-out!
    assert _ingest_v1(client, auth_headers_a).status_code == 200
    after = client.get(f"/api/v1/tenants/{TENANT_A}/members/SYN-M-313672", headers=auth_headers_a).json()
    assert after["risk_score"] == 2.99
    assert after["phone_raw"] == "517-555-0188"
    assert after["consent_opt_out_sticky"] is True
    assert after["is_callable"] is False

    # And a subsequent newer v2 granted MUST NOT lift it!
    newer_granted = {
        "feed_version": "2",
        "delivery_id": "DLV-NEWER-GRANTED",
        "records": [
            _make_v2_record("SYN-M-313672", "2026-12-30T00:00:00Z", outreach="granted")
        ],
    }
    assert _ingest_v2(client, auth_headers_a, payload=newer_granted).status_code == 200
    still_blocked = client.get(
        f"/api/v1/tenants/{TENANT_A}/members/SYN-M-313672", headers=auth_headers_a
    ).json()
    assert still_blocked["is_callable"] is False
    assert still_blocked["consent_opt_out_sticky"] is True
