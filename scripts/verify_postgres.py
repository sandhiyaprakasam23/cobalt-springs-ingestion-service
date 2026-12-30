"""End-to-end verification script strictly requiring a live PostgreSQL database.

Never uses SQLite as a substitute and never logs credentials or member PII.
Usage (PowerShell):
    $env:DATABASE_URL = "postgresql+psycopg2://cobalt_user:<password>@localhost:5432/cobalt_springs_test"
    python scripts/verify_postgres.py
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.config import Settings, get_settings
from app.database import init_db, session_scope
from app.models import ContactOutcome, Member
from app.schemas import ContactOutcomeCreate
from app.services.ingestion import run_ingestion
from app.services.queries import (
    get_admin_status_service,
    get_member_detail_service,
    get_worklist_service,
    record_contact_outcome_service,
)

EXPECTED_TABLES = {
    "tenants",
    "members",
    "member_gaps",
    "claims",
    "ingest_runs",
    "contact_outcomes",
    "audit_events",
}
EXPECTED_UNIQUE_CONSTRAINTS = {
    "members": "uq_members_tenant_member",
    "member_gaps": "uq_member_gaps_tenant_member_code",
    "claims": "uq_claims_natural_key",
}


def _safe_db_label(url_str: str) -> str:
    """Return scheme/host/db without exposing username or password."""
    from sqlalchemy.engine.url import make_url

    parsed = make_url(url_str)
    return f"{parsed.drivername}://{parsed.host}:{parsed.port or 5432}/{parsed.database}"


def _run_alembic(*args: str) -> None:
    cmd = [sys.executable, "-m", "alembic", *args]
    proc = subprocess.run(cmd, cwd=ROOT_DIR, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"alembic {' '.join(args)} failed:\n{proc.stderr or proc.stdout}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify Cobalt Springs end-to-end against live PostgreSQL.")
    parser.add_argument("--tenant", default="cobalt-springs", help="Primary tenant identifier.")
    parser.add_argument("--data-dir", default="data", help="Path to source JSON directory.")
    parser.add_argument(
        "--test-downgrade",
        action="store_true",
        help="Also test alembic downgrade base -> upgrade head (ONLY on empty/disposable test DB!).",
    )
    args = parser.parse_args()

    # Clear cached settings so current env DATABASE_URL is always honored.
    get_settings.cache_clear()
    settings: Settings = get_settings()

    if not settings.database_url.startswith("postgresql"):
        print(
            json.dumps(
                {
                    "status": "FAILED",
                    "reason": "DATABASE_URL must point to PostgreSQL (SQLite is strictly disallowed here).",
                },
                indent=2,
            )
        )
        return 2

    print(f"Target database (credentials redacted): {_safe_db_label(settings.database_url)}")

    # 1. Verify connectivity & PostgreSQL server version
    engine = init_db(settings)
    with engine.connect() as conn:
        pg_version = conn.execute(text("SELECT version()")).scalar_one()
        current_db = conn.execute(text("SELECT current_database()")).scalar_one()

    if args.test_downgrade and "test" not in current_db.lower():
        raise RuntimeError(
            f"Refusing --test-downgrade on database '{current_db}' because its name does not contain 'test'."
        )

    # 2. Run real Alembic migrations against PostgreSQL
    _run_alembic("upgrade", "head")
    if args.test_downgrade:
        _run_alembic("downgrade", "base")
        _run_alembic("upgrade", "head")

    # 3. Inspect live PostgreSQL schema, unique constraints, and foreign keys
    inspector = inspect(engine)
    present_tables = set(inspector.get_table_names())
    missing_tables = sorted(EXPECTED_TABLES - present_tables)
    if missing_tables:
        raise RuntimeError(f"Missing tables in PostgreSQL after migration: {missing_tables}")

    for table, constraint_name in EXPECTED_UNIQUE_CONSTRAINTS.items():
        uqs = {uq.get("name") for uq in inspector.get_unique_constraints(table)}
        if constraint_name not in uqs:
            raise RuntimeError(f"Missing unique constraint '{constraint_name}' on table '{table}'. Found: {uqs}")

    gaps_fks = inspector.get_foreign_keys("member_gaps")
    outcomes_fks = inspector.get_foreign_keys("contact_outcomes")
    if not gaps_fks or not outcomes_fks:
        raise RuntimeError("Expected composite foreign keys on member_gaps and contact_outcomes.")

    # 4. Run first real PostgreSQL ingestion
    data_dir = Path(args.data_dir)
    with session_scope() as session:
        run1 = run_ingestion(session=session, tenant_id=args.tenant, data_dir=data_dir, actor="pg_verify")
        run1_summary = {
            "status": run1.status,
            "total_member_records": run1.total_member_records,
            "inserted": run1.inserted_count,
            "updated": run1.updated_count,
            "unchanged": run1.unchanged_count,
            "rejected": run1.rejected_count,
            "claims_inserted": run1.claims_inserted_count,
        }

    # 5. Record a contact outcome on a callable member and verify DNC member is blocked
    callable_id = "SYN-M-717449"
    dnc_id = "SYN-M-313672"
    with session_scope() as session:
        before_detail = get_member_detail_service(session=session, tenant_id=args.tenant, member_id=callable_id)
        outcomes_before = len(before_detail.contact_outcomes)
        updated_at_before = before_detail.updated_at

        created_outcome = record_contact_outcome_service(
            session=session,
            tenant_id=args.tenant,
            member_id=callable_id,
            payload=ContactOutcomeCreate(outcome="voicemail", recorded_by="pg_verify"),
            actor="pg_verify",
        )
        created_outcome_id = created_outcome.outcome_id

        blocked_status = None
        try:
            record_contact_outcome_service(
                session=session,
                tenant_id=args.tenant,
                member_id=dnc_id,
                payload=ContactOutcomeCreate(outcome="reached", recorded_by="pg_verify"),
                actor="pg_verify",
            )
        except Exception as exc:
            blocked_status = getattr(exc, "status_code", None)
        if blocked_status != 422:
            raise RuntimeError(f"Expected 422 blocking DNC member {dnc_id}, got {blocked_status}")

    # 6. Verify PostgreSQL enforces unique (tenant_id, member_id)
    unique_enforced = False
    try:
        with session_scope() as session:
            session.add(
                Member(
                    tenant_id=args.tenant,
                    member_id=callable_id,
                    first_name="Dup",
                    last_name="Check",
                    care_manager="CM",
                    risk_score=1,
                    open_gap_count=0,
                    payload_hash="dup",
                    data_quality_flags=[],
                )
            )
            session.flush()
    except IntegrityError:
        unique_enforced = True
    if not unique_enforced:
        raise RuntimeError("PostgreSQL did not reject duplicate (tenant_id, member_id).")

    # 7. Second identical ingestion MUST be idempotent and preserve existing contact_outcomes
    with session_scope() as session:
        run2 = run_ingestion(session=session, tenant_id=args.tenant, data_dir=data_dir, actor="pg_verify")
        run2_summary = {
            "status": run2.status,
            "inserted": run2.inserted_count,
            "updated": run2.updated_count,
            "unchanged": run2.unchanged_count,
            "claims_inserted": run2.claims_inserted_count,
            "claims_unchanged": run2.claims_unchanged_count,
        }
        after_detail = get_member_detail_service(session=session, tenant_id=args.tenant, member_id=callable_id)
        if run2.inserted_count != 0 or run2.updated_count != 0:
            raise RuntimeError(f"Second ingestion was not idempotent: {run2_summary}")
        if after_detail.updated_at != updated_at_before:
            raise RuntimeError("Idempotent re-ingest unexpectedly modified member.updated_at.")
        if len(after_detail.contact_outcomes) != outcomes_before + 1:
            raise RuntimeError("Contact outcome did not survive re-ingestion!")
        if not any(o.outcome_id == created_outcome_id for o in after_detail.contact_outcomes):
            raise RuntimeError("Newly created contact outcome missing after re-ingestion!")

        # Clean up ONLY the synthetic verification outcome created by this script
        row = session.query(ContactOutcome).filter_by(outcome_id=created_outcome_id).one_or_none()
        if row is not None:
            session.delete(row)

    # 8. Verify worklist ordering (including UTF-8 care manager) & tenant isolation
    with session_scope() as session:
        wl = get_worklist_service(session=session, tenant_id=args.tenant, care_manager="Engström K.")
        keys = [(-i.open_gap_count, -i.risk_score, i.member_id) for i in wl.items]
        if keys != sorted(keys):
            raise RuntimeError("Worklist ordering mismatch on PostgreSQL.")
        other_status = get_admin_status_service(session=session, tenant_id="other-tenant-isolation-check")
        if other_status.total_members != 0:
            raise RuntimeError("Tenant isolation violation detected on PostgreSQL.")
        main_status = get_admin_status_service(session=session, tenant_id=args.tenant)

    report = {
        "result": "PASS",
        "postgres_version": pg_version.split(",")[0],
        "database_name": current_db,
        "migrations_applied": "head",
        "downgrade_roundtrip_tested": args.test_downgrade,
        "tables_verified": sorted(EXPECTED_TABLES),
        "unique_constraints_verified": EXPECTED_UNIQUE_CONSTRAINTS,
        "duplicate_member_id_rejected": unique_enforced,
        "dnc_member_blocked_status": 422,
        "run_1": run1_summary,
        "run_2_idempotent": run2_summary,
        "outcome_survived_reingest": True,
        "utf8_worklist_verified_count": wl.total_members,
        "tenant_isolation_other_tenant_members": other_status.total_members,
        "final_admin_status_counts": {
            "total_members": main_status.total_members,
            "total_claims": main_status.total_claims,
        },
    }
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
