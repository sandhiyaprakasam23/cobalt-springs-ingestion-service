"""CLI script to ingest an Atlasyn v2 delivery JSON file idempotently."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.config import get_settings
from app.database import init_db, session_scope
from app.services.ingestion import run_ingestion_v2


def main() -> int:
    parser = argparse.ArgumentParser(description="Run idempotent Atlasyn v2 ingestion into PostgreSQL.")
    parser.add_argument("--tenant", default=None, help="Tenant identifier (defaults to DEFAULT_TENANT_ID).")
    parser.add_argument(
        "--file",
        default=None,
        help="Path to Atlasyn v2 JSON file (defaults to <DATA_DIR>/members_v2_overlap.json).",
    )
    args = parser.parse_args()

    settings = get_settings()
    init_db(settings)

    tenant_id = args.tenant or settings.default_tenant_id
    file_path = Path(args.file) if args.file else settings.resolve_data_dir() / "members_v2_overlap.json"

    with session_scope() as session:
        run = run_ingestion_v2(
            session=session,
            tenant_id=tenant_id,
            file_path=file_path,
            actor="cli_ingest_v2",
        )
        summary = {
            "run_id": run.run_id,
            "tenant_id": run.tenant_id,
            "feed_version": run.feed_version,
            "delivery_id": run.delivery_id,
            "status": run.status,
            "total_member_records": run.total_member_records,
            "inserted_count": run.inserted_count,
            "updated_count": run.updated_count,
            "unchanged_count": run.unchanged_count,
            "rejected_count": run.rejected_count,
            "duplicate_count": run.duplicate_count,
            "warning_count": run.warning_count,
            "validation_summary": run.validation_summary,
        }
        print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
