#!/usr/bin/env sh
set -eu

echo "Running Alembic database migrations..."
alembic upgrade head

if [ "${AUTO_INGEST_ON_STARTUP:-false}" = "true" ]; then
  echo "Running idempotent startup ingestion for tenant ${DEFAULT_TENANT_ID:-cobalt-springs}..."
  python scripts/ingest.py --tenant "${DEFAULT_TENANT_ID:-cobalt-springs}" --data-dir "${DATA_DIR:-data}"
fi

echo "Starting Uvicorn server..."
# Ingestion already ran above if AUTO_INGEST_ON_STARTUP=true; prevent duplicate startup run in app lifespan.
AUTO_INGEST_ON_STARTUP=false exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}" --proxy-headers --forwarded-allow-ips="*"
