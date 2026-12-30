# Pre-Deployment Audit — Cobalt Springs Ingestion Service

**Audit Date:** `2026-12-30`  
**Workspace:** `c:\Users\Admin\Desktop\cobalt-springs-ingestion-service`  
**Scope:** Full read-only audit of code, data, tests, migrations, security, Docker, Render config, and docs — plus targeted hardening fixes without rebuilding from scratch.

> **Transparency Note:** No live PostgreSQL server or Docker daemon is installed on this machine, and nothing was pushed to GitHub, deployed, or submitted. All runtime tests below ran against **isolated temporary SQLite databases**. PostgreSQL compatibility was verified statically via **Alembic offline PostgreSQL DDL generation** and **SQLAlchemy PostgreSQL dialect SQL compilation** — **not** against a live PostgreSQL instance.

---

## 1. Checks Performed

1. **Source Data Inventory (`data/`):** Verified all **7/7** original JSON files exist unmodified (`members_page_1..5.json`, `recent_claims.json`, `metadata.json`):
   - `members_page_1.json` (25 rows, 12,378 bytes)
   - `members_page_2.json` (25 rows, 12,363 bytes)
   - `members_page_3.json` (25 rows, 12,352 bytes)
   - `members_page_4.json` (25 rows, 12,382 bytes)
   - `members_page_5.json` (15 rows, 7,442 bytes)
   - `recent_claims.json` (4 informational claims, 637 bytes)
   - `metadata.json` (943 bytes)
   - Executed `scripts/validate_data.py`: confirmed **115** total member records, **115** unique `member_id`s, **0** exact duplicates, **4** valid claims (**0** unknown members), **8** `do_not_contact: true` members (**5** with `phone: true`), **0** rejected records.
2. **Code & Architecture Review:** Inspected `app/config.py`, `app/database.py`, `app/main.py`, `app/models/entities.py`, `app/core/{eligibility,logging,security,validators}.py`, `app/repositories/store.py`, `app/services/{ingestion,queries}.py`, `app/api/{health,tenants,admin}.py`, `app/templates/admin_status.html`, `migrations/env.py`, `migrations/versions/0001_initial_schema.py`, and `scripts/{ingest.py,start.sh,validate_data.py}`.
3. **Line-Ending & Container Check:** Confirmed `scripts/start.sh` uses Unix LF endings (`has_CRLF= False`, safe for Linux `python:3.12-slim`).
4. **Secret Scan:** Confirmed `.env` does not exist on disk and regex scan found no real tokens/API keys/secrets in source files.
5. **Docs & Deployment Config Check:** Reviewed `Dockerfile`, `docker-compose.yml`, `render.yaml`, `.env.example`, `.gitignore`, `.dockerignore`, `README.md`, `ARCHITECTURE.md` (290 words, limit 300), and `AI_USAGE.md` (134 words, limit 150).
6. **Git Check:** Confirmed `.git/` does not exist yet — nothing has been committed or pushed.

---

## 2. Issues Found & Fixed During This Audit

| Severity | Finding | Resolution Applied |
|---|---|---|
| **High (Security)** | `POST /api/v1/tenants/{tenant_id}/ingest` accepted arbitrary `payload.data_dir` filesystem paths in the HTTP body (path traversal / arbitrary directory read risk). | Added `allow_ingest_data_dir_override: bool = False` in `app/config.py`; `app/api/tenants.py` now returns `403 Forbidden` if a caller supplies `data_dir` unless explicitly enabled. Covered by new test `test_ingest_rejects_arbitrary_data_dir_override_by_default`. |
| **Medium (Ops/Data)** | `scripts/start.sh` ran `python scripts/ingest.py` when `AUTO_INGEST_ON_STARTUP=true`, and `app/main.py` lifespan **also** ran ingestion under the same flag — causing 2 ingest runs on every container boot (so `/api/v1/admin/status` would show `inserted=0, unchanged=115` after initial deploy). | Updated `scripts/start.sh` to pass `AUTO_INGEST_ON_STARTUP=false` when exec'ing `uvicorn` after `scripts/ingest.py` finishes. |
| **Low (Determinism)** | `Member.outcomes` relationship ordered only by `desc(ContactOutcome.contacted_at)`, leaving ties non-deterministic. | Added `desc(ContactOutcome.id)` as tie-breaker in `app/models/entities.py`. |

---

## 3. Tests Executed & Actual Results

### Expanded Test Suite (`python -m pytest -v` — **SQLite**, NOT live PostgreSQL)
The original 12 tests missed several edge cases (`/ready` `503`, member updates preserving outcomes, `phone=false` consent, partial consent dicts, combined DNC + deceased reasons, same `member_id` across two tenants, arbitrary `data_dir` rejection, `ADMIN_STATUS_TOKEN` auth, timezone equality, corrupt JSON failure status, PostgreSQL URL normalization, and PostgreSQL upsert SQL compilation). **9 tests were added (21 total).**

- **Command:** `python -m pytest -v`
- **Actual result:** **`21 passed, 0 failed, 2 warnings in 13.58s`** (exit code `0`)
  - *Warnings:* third-party deprecation notices from `anyio`/`starlette.testclient` (`httpx` vs `httpx2`).
- **Database engine used for runtime tests:** Isolated file-backed **SQLite** with `PRAGMA foreign_keys=ON`.

### Static PostgreSQL Checks (Offline — NOT a live PostgreSQL server)
- **`alembic upgrade head --sql` (`postgresql+psycopg2://...`):** Generated valid PostgreSQL DDL (`SERIAL`, `TIMESTAMP WITH TIME ZONE`, `NUMERIC(10,4)`, `JSON`, `BOOLEAN DEFAULT true/false`, `uq_members_tenant_member`, `uq_member_gaps_tenant_member_code`, `uq_claims_natural_key`, composite indexes, FKs).
- **SQLAlchemy `postgresql.dialect()` compilation check:** Confirmed both `Member` and `Claim` upserts compile to valid `INSERT ... ON CONFLICT ON CONSTRAINT <constraint_name> DO UPDATE ...`.
- **Render URL normalization check:** Confirmed `postgres://` and `postgresql://` both normalize to `postgresql+psycopg2://`.

---

## 4. Security Issues & Remaining Risks

| Severity | Issue | Status | Notes |
|---|---|---|---|
| **High** | Arbitrary `data_dir` override on `POST /ingest` | **Fixed** | Disabled by default (`allow_ingest_data_dir_override=False` -> `403`). |
| **Medium** | `GET /api/v1/admin/status?tenant_id=...` has no auth when `ADMIN_STATUS_TOKEN` is blank | **Open (Configurable)** | Only exposes aggregate counts (no names/phones/tokens/member IDs). Set `ADMIN_STATUS_TOKEN` in Render/production if you want to lock down tenant count enumeration. |
| **Medium** | `docker-compose.yml` has default local dev fallback values (`cobalt_dev_password_change_me`, `change-me-local-dev-token`) | **Open (Dev Only)** | Safe for local Docker Compose; override both via `.env` for any shared host. Render (`render.yaml`) sets `API_BEARER_TOKEN` and `ADMIN_STATUS_TOKEN` with `sync: false` (no hardcoded secrets). |
| **Low** | No HTTP rate limiting on API endpoints | **Accepted / Out of Scope** | Add reverse-proxy / platform rate limiting (or Redis middleware) for multi-tenant internet traffic. |
| **Low** | Concurrent identical ingestions of a brand-new member may skew `inserted_count` vs `updated_count` | **Accepted** | `ON CONFLICT DO UPDATE` prevents duplicate rows and data corruption; exact concurrent counters would use PostgreSQL `RETURNING (xmax = 0)`. |
| **Low** | `MemberDetailResponse` returns `first_name`, `last_name`, `phone_raw` | **Intentional** | Protected behind strict tenant-scoped Bearer auth; list endpoint, worklist endpoint, admin status page, and logs never expose names or phones. |
| **Low** | `data_quality_flags` for `probable_duplicate_pair` is not included in `payload_hash` | **Accepted** | If a near-duplicate arrives in a later run, the earlier row stays `unchanged` while the new row is flagged. |

---

## 5. Missing Requirements / Pre-Submission Items

- **No application code requirements are missing.**
- **Editable placeholder still present:** `AI_USAGE.md` contains `[REPLACE WITH YOUR ACTUAL ACTIONS ...]` — you must replace this with your actual personal review/testing steps before submitting.
- **Render Free PostgreSQL expiration:** `render.yaml` uses `plan: free` PostgreSQL, which Render expires after 30 days (acceptable for assessment demo; upgrade for long-term hosting).
- **Live PostgreSQL & deployment not yet executed** (see below).

---

## 6. PostgreSQL Verification Status

| Check | Status | Details |
|---|---|---|
| Alembic PostgreSQL DDL generation (`--sql`) | **PASS (static)** | Valid PostgreSQL 16 DDL generated offline |
| SQLAlchemy `ON CONFLICT` compilation | **PASS (static)** | Matches `uq_members_tenant_member` & `uq_claims_natural_key` |
| Alembic `upgrade head` / `downgrade base` on SQLite | **PASS (SQLite)** | Clean round-trip on temp SQLite DB |
| Live PostgreSQL migration + ingestion + pytest | **BLOCKED** | Docker Desktop and `psql` are not installed on this machine; no `TEST_DATABASE_URL` PostgreSQL instance was provided |

---

## 7. Exact Next Steps for Deployment (Do Only After Your Approval)

1. **Test on real PostgreSQL locally (recommended first):**
   - Install Docker Desktop, copy `.env.example` to `.env`, set a strong `POSTGRES_PASSWORD` and `API_BEARER_TOKEN`, and run:
     ```powershell
     docker compose up --build
     ```
   - Verify `http://localhost:8000/ready` returns `{"status":"ready","database":"connected"}` and `/api/v1/admin/status` shows **115 members**, **4 claims**, **`inserted_count: 115`**, **`rejected_count: 0`**.
   - Re-run `POST /api/v1/tenants/cobalt-springs/ingest` with your Bearer token and confirm `inserted_count: 0, updated_count: 0, unchanged_count: 115`.
2. **Edit `AI_USAGE.md`:** Replace the placeholder line with your actual personal review/testing work (keep total <= 150 words).
3. **Initialize Git & push to GitHub (after reviewing `.gitignore`):**
   ```powershell
   git init
   git add .
   git status   # Confirm .env and *.db are NOT staged
   git commit -m "Cobalt Springs idempotent ingest-and-merge service"
   git remote add origin <your-github-repo-url>
   git push -u origin main
   ```
4. **Deploy on Render:**
   - Render Dashboard → **New → Blueprint** → select your GitHub repo (`render.yaml`).
   - Supply your secret `API_BEARER_TOKEN` (and optional `ADMIN_STATUS_TOKEN`).
   - Wait for build → `alembic upgrade head` → single startup ingest → `/ready` health check.
5. **Verify live deployment URLs:**
   - `GET <live-url>/health` → `200 ok`
   - `GET <live-url>/ready` → `200 ready`
   - `GET <live-url>/api/v1/admin/status` → `115` members, `4` claims, `inserted_count: 115`, no PII
   - Authenticated `GET <live-url>/api/v1/tenants/cobalt-springs/members` and `/worklist/Engstr%C3%B6m%20K.`
   - Authenticated `POST` outcome on a callable member + confirm `422` on a `do_not_contact` member.

---

## 8. Acceptance Requirement Matrix (`PASS` / `FAIL` / `BLOCKED`)

| Requirement | Status | Basis |
|---|---|---|
| All 7 JSON files present & unmodified in `data/` | **PASS** | Verified file sizes & `scripts/validate_data.py` |
| Actual source counts documented (115 members, 4 claims) | **PASS** | `docs/PHASE1_REPORT.md` & `README.md` |
| Data validation report & no silent repair | **PASS** | Tested on all 5 bad phones, 2 post-snapshot timestamps, 3 probable dup pairs |
| PostgreSQL schema, unique constraints, indexes & Alembic migrations | **PASS (static)** / **BLOCKED (live PG)** | Offline PG DDL + SQLite round-trip passed; live PG not installed locally |
| Tenant isolation & Bearer auth (`401` / `403` / same ID across tenants) | **PASS** | Verified by 3 tests (SQLite) |
| Idempotent ingestion preserves `contact_outcomes` | **PASS** | Tested for both identical re-run (`unchanged=115`) & member update (`updated=1`) |
| Member lookup, pagination, care-manager filter (incl. UTF-8 `Engström K.`), search | **PASS** | Verified by pytest (SQLite) |
| Worklist ranking (`open_gap_count DESC`, `risk_score DESC`, `member_id ASC`, no CBP/GSD preference) | **PASS** | Verified on synthetic tie cases & real `Engström K.` panel |
| Missing/malformed consent, `do_not_contact`, and `deceased_date` fail-closed | **PASS** | All combinations tested (`phone=false`, partial dict, DNC+`phone=true`, DNC+deceased) |
| Non-callable members blocked from outreach outcome logging (`422`) | **PASS** | Verified on API + audit event logging |
| Contact outcomes persist across application restarts | **PASS** | Verified with fresh FastAPI instance against temp file-backed SQLite DB |
| `/health` & `/ready` (including `503` when DB unavailable) | **PASS** | Verified by pytest |
| `/api/v1/admin/status` minimal HTML/JSON page with no PII | **PASS** | Verified HTML/JSON output + optional `ADMIN_STATUS_TOKEN` |
| Structured logging redacts PII & secrets | **PASS** | Verified by unit test |
| Arbitrary `data_dir` override blocked in production | **PASS** | Fixed & verified (`403 Forbidden`) |
| `Dockerfile`, `docker-compose.yml`, `render.yaml`, `.env.example`, `.gitignore` | **PASS (review)** / **BLOCKED (build)** | Static review passed & double-ingest fixed; Docker not installed to execute build |
| `README.md` complete | **PASS** | All required sections present |
| `ARCHITECTURE.md` <= 300 words | **PASS** | 290 words |
| `AI_USAGE.md` <= 150 words | **PASS** *(edit placeholder)* | 134 words; replace personal actions placeholder before submitting |
| Live PostgreSQL end-to-end verification | **BLOCKED** | Requires Docker Desktop or external PostgreSQL instance |
| Hosted deployment & live URL verification | **BLOCKED** | Awaiting your approval, GitHub push, Render account, and Bearer token |
