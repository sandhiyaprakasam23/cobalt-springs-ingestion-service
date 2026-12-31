"""Tenant-scoped SQLAlchemy repositories with PostgreSQL-native upserts."""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import Session, selectinload

from app.models import AuditEvent, Claim, ContactOutcome, IngestDelivery, IngestRun, Member, MemberGap, Tenant


def _get_upsert_fn(session: Session):
    dialect_name = session.get_bind().dialect.name
    if dialect_name == "postgresql":
        return postgresql.insert
    return sqlite.insert


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class TenantRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def upsert_tenant(
        self,
        *,
        tenant_id: str,
        display_name: str,
        api_version: str | None = None,
        snapshot_date: date | None = None,
    ) -> Tenant:
        existing = self.session.get(Tenant, tenant_id)
        now = utcnow()
        if existing is None:
            tenant = Tenant(
                tenant_id=tenant_id,
                display_name=display_name,
                api_version=api_version,
                snapshot_date=snapshot_date,
                is_active=True,
                created_at=now,
                updated_at=now,
            )
            self.session.add(tenant)
            self.session.flush()
            return tenant
        changed = False
        if api_version and existing.api_version != api_version:
            existing.api_version = api_version
            changed = True
        if snapshot_date and existing.snapshot_date != snapshot_date:
            existing.snapshot_date = snapshot_date
            changed = True
        if changed:
            existing.updated_at = now
            self.session.flush()
        return existing


class MemberRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get_by_member_id(self, tenant_id: str, member_id: str, *, include_relations: bool = False) -> Member | None:
        stmt = select(Member).where(Member.tenant_id == tenant_id, Member.member_id == member_id)
        if include_relations:
            stmt = stmt.options(selectinload(Member.gaps), selectinload(Member.outcomes))
        return self.session.execute(stmt).scalar_one_or_none()

    def get_existing_hashes(self, tenant_id: str, member_ids: list[str]) -> dict[str, str]:
        if not member_ids:
            return {}
        stmt = select(Member.member_id, Member.payload_hash).where(
            Member.tenant_id == tenant_id,
            Member.member_id.in_(member_ids),
        )
        return {mid: phash for mid, phash in self.session.execute(stmt).all()}

    def upsert_member_record(self, row: dict[str, Any]) -> str:
        """
        Idempotently upsert a member record keyed by (tenant_id, member_id).
        Uses PostgreSQL INSERT ... ON CONFLICT DO UPDATE (with SQLite parity for unit tests).
        Returns "inserted", "updated", or "unchanged".
        """
        existing_hash = self.session.execute(
            select(Member.payload_hash).where(
                Member.tenant_id == row["tenant_id"],
                Member.member_id == row["member_id"],
            )
        ).scalar_one_or_none()

        if existing_hash is not None and existing_hash == row["payload_hash"]:
            return "unchanged"

        insert_fn = _get_upsert_fn(self.session)
        now = utcnow()
        values = {**row, "created_at": now, "updated_at": now}
        stmt = insert_fn(Member).values(**values)
        update_cols = {
            k: stmt.excluded[k]
            for k in row.keys()
            if k not in ("tenant_id", "member_id", "created_at")
        }
        update_cols["updated_at"] = now
        if self.session.get_bind().dialect.name == "postgresql":
            stmt = stmt.on_conflict_do_update(
                constraint="uq_members_tenant_member",
                set_=update_cols,
            )
        else:
            stmt = stmt.on_conflict_do_update(
                index_elements=["tenant_id", "member_id"],
                set_=update_cols,
            )
        self.session.execute(stmt)
        return "inserted" if existing_hash is None else "updated"

    def replace_member_gaps(
        self,
        *,
        tenant_id: str,
        member_id: str,
        measure_codes: list[str],
        snapshot_date: date | None,
    ) -> None:
        normalized_codes = sorted({code.strip() for code in measure_codes if isinstance(code, str) and code.strip()})
        existing_rows = list(
            self.session.execute(
                select(MemberGap.measure_code).where(
                    MemberGap.tenant_id == tenant_id,
                    MemberGap.member_id == member_id,
                )
            ).scalars().all()
        )
        if sorted(existing_rows) == normalized_codes:
            return
        self.session.execute(
            delete(MemberGap).where(
                MemberGap.tenant_id == tenant_id,
                MemberGap.member_id == member_id,
            )
        )
        now = utcnow()
        for code in normalized_codes:
            self.session.add(
                MemberGap(
                    tenant_id=tenant_id,
                    member_id=member_id,
                    measure_code=code,
                    snapshot_date=snapshot_date,
                    status="open",
                    created_at=now,
                )
            )

    def list_members(
        self,
        *,
        tenant_id: str,
        page: int,
        page_size: int,
        care_manager: str | None = None,
        search: str | None = None,
    ) -> tuple[list[Member], int]:
        filters = [Member.tenant_id == tenant_id]
        if care_manager:
            filters.append(Member.care_manager == care_manager)
        if search:
            term = search.strip()
            if term:
                filters.append(Member.member_id.ilike(f"%{term}%"))

        total = self.session.execute(
            select(func.count()).select_from(Member).where(*filters)
        ).scalar_one()

        stmt = (
            select(Member)
            .where(*filters)
            .options(selectinload(Member.gaps), selectinload(Member.outcomes))
            .order_by(Member.member_id.asc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        rows = list(self.session.execute(stmt).scalars().all())
        return rows, int(total)

    def get_worklist(self, *, tenant_id: str, care_manager: str) -> list[Member]:
        """
        Return all members assigned to a care manager ordered strictly by:
        open_gap_count DESC, risk_score DESC, member_id ASC (no preference between CBP and GSD).
        """
        stmt = (
            select(Member)
            .where(Member.tenant_id == tenant_id, Member.care_manager == care_manager)
            .options(selectinload(Member.gaps), selectinload(Member.outcomes))
            .order_by(
                Member.open_gap_count.desc(),
                Member.risk_score.desc(),
                Member.member_id.asc(),
            )
        )
        return list(self.session.execute(stmt).scalars().all())

    def existing_member_id_set(self, tenant_id: str) -> set[str]:
        rows = self.session.execute(
            select(Member.member_id).where(Member.tenant_id == tenant_id)
        ).scalars().all()
        return set(rows)

    def count_members(self, tenant_id: str) -> int:
        return int(
            self.session.execute(
                select(func.count()).select_from(Member).where(Member.tenant_id == tenant_id)
            ).scalar_one()
        )


class ClaimRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def upsert_claim(self, row: dict[str, Any]) -> str:
        existing_hash = self.session.execute(
            select(Claim.payload_hash).where(
                Claim.tenant_id == row["tenant_id"],
                Claim.member_id == row["member_id"],
                Claim.code == row["code"],
                Claim.service_date == row["service_date"],
                Claim.received_date == row["received_date"],
            )
        ).scalar_one_or_none()

        if existing_hash is not None and existing_hash == row["payload_hash"]:
            return "unchanged"

        insert_fn = _get_upsert_fn(self.session)
        now = utcnow()
        values = {**row, "created_at": now, "updated_at": now}
        stmt = insert_fn(Claim).values(**values)
        if self.session.get_bind().dialect.name == "postgresql":
            stmt = stmt.on_conflict_do_update(
                constraint="uq_claims_natural_key",
                set_={
                    "note": stmt.excluded.note,
                    "payload_hash": stmt.excluded.payload_hash,
                    "updated_at": now,
                },
            )
        else:
            stmt = stmt.on_conflict_do_update(
                index_elements=["tenant_id", "member_id", "code", "service_date", "received_date"],
                set_={
                    "note": stmt.excluded.note,
                    "payload_hash": stmt.excluded.payload_hash,
                    "updated_at": now,
                },
            )
        self.session.execute(stmt)
        return "inserted" if existing_hash is None else "updated"

    def list_for_member(self, tenant_id: str, member_id: str) -> list[Claim]:
        stmt = (
            select(Claim)
            .where(Claim.tenant_id == tenant_id, Claim.member_id == member_id)
            .order_by(Claim.service_date.desc(), Claim.code.asc())
        )
        return list(self.session.execute(stmt).scalars().all())

    def count_claims(self, tenant_id: str) -> int:
        return int(
            self.session.execute(
                select(func.count()).select_from(Claim).where(Claim.tenant_id == tenant_id)
            ).scalar_one()
        )


class OutcomeRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def add_outcome(self, outcome: ContactOutcome) -> ContactOutcome:
        self.session.add(outcome)
        self.session.flush()
        return outcome

    def count_outcomes(self, tenant_id: str) -> int:
        return int(
            self.session.execute(
                select(func.count()).select_from(ContactOutcome).where(ContactOutcome.tenant_id == tenant_id)
            ).scalar_one()
        )


class IngestRunRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get_latest(self, tenant_id: str) -> IngestRun | None:
        stmt = (
            select(IngestRun)
            .where(IngestRun.tenant_id == tenant_id)
            .order_by(IngestRun.started_at.desc(), IngestRun.id.desc())
            .limit(1)
        )
        return self.session.execute(stmt).scalar_one_or_none()

    def get_last_successful(self, tenant_id: str) -> IngestRun | None:
        stmt = (
            select(IngestRun)
            .where(
                IngestRun.tenant_id == tenant_id,
                IngestRun.status.in_(["completed", "completed_with_warnings"]),
                IngestRun.completed_at.is_not(None),
            )
            .order_by(IngestRun.completed_at.desc(), IngestRun.id.desc())
            .limit(1)
        )
        return self.session.execute(stmt).scalar_one_or_none()


class IngestDeliveryRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get_delivery(self, tenant_id: str, delivery_id: str) -> IngestDelivery | None:
        stmt = select(IngestDelivery).where(
            IngestDelivery.tenant_id == tenant_id,
            IngestDelivery.delivery_id == delivery_id,
        )
        return self.session.execute(stmt).scalar_one_or_none()

    def record_delivery(
        self,
        *,
        tenant_id: str,
        delivery_id: str,
        feed_version: str,
        payload_hash: str,
        run_id: str,
    ) -> None:
        self.session.add(
            IngestDelivery(
                tenant_id=tenant_id,
                delivery_id=delivery_id,
                feed_version=feed_version,
                payload_hash=payload_hash,
                run_id=run_id,
                received_at=utcnow(),
            )
        )


class AuditRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def record(
        self,
        *,
        event_id: str,
        tenant_id: str,
        event_type: str,
        entity_type: str | None = None,
        entity_id: str | None = None,
        actor: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.session.add(
            AuditEvent(
                event_id=event_id,
                tenant_id=tenant_id,
                event_type=event_type,
                entity_type=entity_type,
                entity_id=entity_id,
                actor=actor,
                details=details,
                created_at=utcnow(),
            )
        )
