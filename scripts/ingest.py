"""CLI script to run idempotent ingestion for a tenant directly against the database."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.config import get_settings
from app.database import Base, init_db, session_scope
from app.services.ingestion import run_ingestion


def main() -> int:
    parser = argparse.ArgumentParser(description="Run idempotent ingestion into PostgreSQL.")
    parser.add_argument("--tenant", default=None, help="Tenant identifier (defaults to DEFAULT_TENANT_ID).")
    parser.add_argument("--data-dir", default=None, help="Directory with JSON source files (defaults to DATA_DIR).")
    parser.add_argument("--create-tables", action="store_true", help="Create missing tables (use Alembic in prod).")
    args = parser.parse_args()

    settings = get_settings()
    engine = init_db(settings)
    if args.create_tables:
        Base.metadata.create_all(bind=engine)

    tenant_id = args.tenant or settings.default_tenant_id
    data_dir = Path(args.data_dir) if args.data_dir else settings.resolve_data_dir()

    with session_scope() as session:
        run = run_ingestion(
            session=session,
            tenant_id=tenant_id,
            data_dir=data_dir,
            actor="cli_ingest",
        )
        summary = {
            "run_id": run.run_id,
            "tenant_id": run.tenant_id,
            "status": run.status,
            "total_member_records": run.total_member_records,
            "total_claim_records": run.total_claim_records,
            "inserted_count": run.inserted_count,
            "updated_count": run.updated_count,
            "unchanged_count": run.unchanged_count,
            "rejected_count": run.rejected_count,
            "duplicate_count": run.duplicate_count,
            "claims_inserted_count": run.claims_inserted_count,
            "claims_unchanged_count": run.claims_unchanged_count,
            "claims_rejected_count": run.claims_rejected_count,
            "warning_count": run.warning_count,
        }
        print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
