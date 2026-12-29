"""PostgreSQL queue of rehearsal proposals and concert plans (2026-12-29). Taking the next plan locks its row and skips
the locked ones, so two servers would never calculate the same plan."""
from datetime import datetime
from typing import Optional
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, DateTime, ForeignKey, Identity, Index, Integer, String, delete, func, select, update
from sqlalchemy.dialects.postgresql import JSONB, UUID as PgUUID
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Mapped, Session, mapped_column

from backend.application.plan_jobs import FAILED, MAX_ATTEMPTS, PENDING, ClaimedPlan, public
from backend.infrastructure.analysis_repository import Base


class PlanJobRow(Base):
    __tablename__ = 'plan_jobs'
    __table_args__ = (Index('ix_plan_jobs_state_seq', 'state', 'seq'), Index('ix_plan_jobs_owner_id', 'owner_id'))
    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    seq: Mapped[int] = mapped_column(BigInteger, Identity(), nullable=False, unique=True)
    owner_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    request: Mapped[dict] = mapped_column(JSONB, nullable=False)
    state: Mapped[str] = mapped_column(String(10), nullable=False)
    # Only read when the browser collects a finished plan: a poll while it waits moves a few bytes.
    result: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True, deferred=True)
    error: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class PostgresPlanJobRepository:
    def __init__(self, engine: Engine):
        self.engine = engine

    def add(self, owner, kind, request, now) -> UUID:
        job_id = uuid4()
        with Session(self.engine) as session, session.begin():
            session.add(PlanJobRow(id=job_id, owner_id=owner, kind=kind, request=request, state='waiting', attempts=0,
                                   created_at=now))
        return job_id

    def pending_of(self, owner) -> int:
        with Session(self.engine) as session:
            return session.scalar(select(func.count()).select_from(PlanJobRow)
                                  .where(PlanJobRow.owner_id == owner, PlanJobRow.state.in_(PENDING)))

    def find(self, owner, job_id) -> Optional[dict]:
        with Session(self.engine) as session:
            row = session.execute(select(PlanJobRow.seq, PlanJobRow.state, PlanJobRow.error)
                                  .where(PlanJobRow.id == job_id, PlanJobRow.owner_id == owner)).first()
            if row is None:
                return None
            ahead = session.scalar(select(func.count()).select_from(PlanJobRow)
                                   .where(PlanJobRow.state.in_(PENDING), PlanJobRow.seq < row.seq)) \
                if row.state in PENDING else 0
            result = session.scalar(select(PlanJobRow.result).where(PlanJobRow.id == job_id)) if row.state == 'done' else None
            return public(job_id, row.state, ahead, result, row.error)

    def claim_next(self, now, stale_before) -> Optional[ClaimedPlan]:
        with Session(self.engine) as session, session.begin():
            stale = (PlanJobRow.state == 'running') & (PlanJobRow.started_at < stale_before)
            session.execute(update(PlanJobRow).where(stale, PlanJobRow.attempts >= MAX_ATTEMPTS)
                            .values(state='failed', error=FAILED, finished_at=now))
            session.execute(update(PlanJobRow).where(stale).values(state='waiting'))
            row = session.execute(select(PlanJobRow.id, PlanJobRow.owner_id, PlanJobRow.kind, PlanJobRow.request)
                                  .where(PlanJobRow.state == 'waiting').order_by(PlanJobRow.seq).limit(1)
                                  .with_for_update(skip_locked=True)).first()
            if row is None:
                return None
            session.execute(update(PlanJobRow).where(PlanJobRow.id == row.id)
                            .values(state='running', started_at=now, attempts=PlanJobRow.attempts + 1))
            return ClaimedPlan(row.id, row.owner_id, row.kind, row.request)

    def finish(self, job_id, result, error, now) -> None:
        with Session(self.engine) as session, session.begin():
            session.execute(update(PlanJobRow).where(PlanJobRow.id == job_id)
                            .values(state='failed' if error else 'done', result=result, error=error, finished_at=now))

    def forget_finished(self, before) -> None:
        with Session(self.engine) as session, session.begin():
            session.execute(delete(PlanJobRow).where(PlanJobRow.finished_at < before))

    def busy(self) -> int:
        with Session(self.engine) as session:
            return session.scalar(select(func.count()).select_from(PlanJobRow).where(PlanJobRow.state.in_(PENDING)))
