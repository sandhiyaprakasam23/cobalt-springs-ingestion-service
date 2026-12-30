# Scaling Architecture Note (5M Records per Tenant)

At 5 million members per tenant, synchronous single-process JSON ingestion inside a web request will exhaust memory and HTTP timeouts. I would evolve the service into an asynchronous, queue-backed pipeline while preserving the same idempotent storage contract.

## Ingestion Pipeline & Backpressure
1. **API Admission:** `POST /ingest` validates tenant authorization, writes a `pending` `ingest_runs` row, stores raw page manifests in object storage (S3/GCS), and publishes chunk jobs to a durable queue (SQS/Kafka/RabbitMQ). It returns `202 Accepted` immediately.
2. **Bounded Workers & Backpressure:** Stateless worker pods consume messages with explicit prefetch limits (`concurrency × batch_size`). When queue depth or PostgreSQL write latency rises, workers shed fetch rate and upstream callers receive `429 Too Many Requests` with `Retry-After` (matching the source API contract). Dead-letter queues isolate poison records without halting valid pages.
3. **Chunked Batching:** Workers stream records in batches of 1,000–5,000 rows, pre-compute canonical `payload_hash` values in memory, filter unchanged rows via hash lookup, and execute bulk PostgreSQL `COPY` into a staging table followed by a set-based `INSERT ... ON CONFLICT (tenant_id, member_id) DO UPDATE WHERE members.payload_hash IS DISTINCT FROM EXCLUDED.payload_hash`. This eliminates per-row round-trips and keeps identical re-runs effectively write-free.

## Indexes & Partitioning
Maintain composite indexes on `(tenant_id, care_manager, open_gap_count DESC, risk_score DESC, member_id ASC)` for worklist queries and `(tenant_id, member_id)` for lookups. Hash-partition `members` and `member_gaps` by `tenant_id` (or range-partition append-only `contact_outcomes` and `audit_events` by month) to bound B-tree size, accelerate `VACUUM`, and isolate tenant hotspots.

## Storage Trade-offs
PostgreSQL provides ACID transactions, strict uniqueness, and predictable worklist joins, avoiding cross-service consistency bugs. The trade-off is higher write amplification and vertical scaling cost than an LSM store (e.g., Cassandra/DynamoDB), mitigated by hash-guarded batch upserts, partitioning, and read replicas for reporting.
