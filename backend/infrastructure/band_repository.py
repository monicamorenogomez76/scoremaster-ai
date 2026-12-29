from datetime import date, datetime
from typing import Optional
from uuid import UUID, uuid4

from sqlalchemy import (Boolean, CheckConstraint, DateTime, and_, or_, ForeignKey, Index, Integer, String, UniqueConstraint, delete, false, func, select,
                        text, update)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID, insert
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Mapped, Session, mapped_column

from backend.application.bands import (DEFAULT_BAND_NAME, Band, BandDraft, BandMusician, Membership, MusicianAlreadyInBand,
                                       MusicianConcert, PassageMark)
from backend.infrastructure.analysis_repository import Base


class StoredEnsemble(Base):
    __tablename__ = 'ensembles'
    __table_args__ = (Index('ix_ensembles_user_id', 'user_id'),
                      Index('uq_ensembles_active', 'user_id', unique=True, postgresql_where=text('is_active')))
    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    locality: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    place: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    rehearsal_weekdays: Mapped[list] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    rehearsal_time: Mapped[Optional[str]] = mapped_column(String(5), nullable=True)
    rehearsal_minutes: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    profile: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    section_levels: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class StoredBandMusician(Base):
    """A musician of a band with an account of their own (2026-12-02), by the email of that account."""
    __tablename__ = 'band_musicians'
    __table_args__ = (UniqueConstraint('ensemble_id', 'email', name='uq_band_musicians_email'),
                      Index('ix_band_musicians_email', 'email'))
    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    ensemble_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey('ensembles.id', ondelete='CASCADE'),
                                              nullable=False)
    email: Mapped[str] = mapped_column(String(254), nullable=False)
    instrument: Mapped[str] = mapped_column(String(80), nullable=False)
    part_number: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class StoredPassageMark(Base):
    """How a musician is doing with a passage of their part (2026-12-02)."""
    __tablename__ = 'passage_marks'
    __table_args__ = (UniqueConstraint('musician_id', 'work_id', 'part', 'measure_range', name='uq_passage_marks_passage'),
                      CheckConstraint("status in ('ready', 'hard')", name='ck_passage_marks_status'),
                      Index('ix_passage_marks_work_id', 'work_id'))
    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    musician_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey('band_musicians.id', ondelete='CASCADE'),
                                              nullable=False)
    work_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey('works.id', ondelete='CASCADE'), nullable=False)
    part: Mapped[str] = mapped_column(String(200), nullable=False)
    measure_range: Mapped[str] = mapped_column(String(40), nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


def _musician(row: StoredBandMusician) -> BandMusician:
    return BandMusician(row.id, row.email, row.instrument, row.part_number)


def _values(draft: BandDraft) -> dict:
    return dict(name=draft.name, locality=draft.locality, place=draft.place, rehearsal_weekdays=list(draft.rehearsal_weekdays),
                rehearsal_time=draft.rehearsal_time, rehearsal_minutes=draft.rehearsal_minutes, profile=dict(draft.profile),
                section_levels=dict(draft.section_levels))


def _band(row: StoredEnsemble) -> Band:
    return Band(row.id, BandDraft(row.name, row.locality, row.place, tuple(row.rehearsal_weekdays), row.rehearsal_time,
                                  row.rehearsal_minutes, dict(row.profile), dict(row.section_levels)), row.is_active)


def active_band(session: Session, user_id: UUID) -> Optional[StoredEnsemble]:
    return session.scalars(select(StoredEnsemble).where(StoredEnsemble.user_id == user_id, StoredEnsemble.is_active)).first()


def update_active_profile(session: Session, user_id: UUID, changes: dict) -> dict:
    """Merges the changes into the active band's template, creating «Mi banda» if there is none."""
    row = active_band(session, user_id)
    if row is None:
        row = StoredEnsemble(id=uuid4(), user_id=user_id, name=DEFAULT_BAND_NAME, profile=dict(changes), is_active=True)
        session.add(row)
    else:
        row.profile = {**row.profile, **changes}
        row.updated_at = func.now()
    session.flush()
    return dict(row.profile)


class PostgresBandRepository:
    """Every query is scoped to the owner; at most one band is active (partial unique index)."""

    def __init__(self, engine: Engine):
        self.engine = engine

    def _owned(self, session: Session, user_id: UUID, band_id: UUID) -> Optional[StoredEnsemble]:
        row = session.get(StoredEnsemble, band_id)
        return row if row is not None and row.user_id == user_id else None

    def list_bands(self, user_id: UUID) -> list[Band]:
        with Session(self.engine) as session:
            rows = session.scalars(select(StoredEnsemble).where(StoredEnsemble.user_id == user_id)
                                   .order_by(StoredEnsemble.created_at, StoredEnsemble.name)).all()
            return [_band(row) for row in rows]

    def get_band(self, user_id: UUID, band_id: UUID) -> Optional[Band]:
        with Session(self.engine) as session:
            row = self._owned(session, user_id, band_id)
            return _band(row) if row else None

    def create_band(self, user_id: UUID, draft: BandDraft) -> Band:
        """The first band of a director is the active one."""
        with Session(self.engine) as session, session.begin():
            row = StoredEnsemble(id=uuid4(), user_id=user_id, is_active=active_band(session, user_id) is None, **_values(draft))
            session.add(row)
            session.flush()
            return _band(row)

    def update_band(self, user_id: UUID, band_id: UUID, draft: BandDraft) -> Optional[Band]:
        with Session(self.engine) as session, session.begin():
            row = self._owned(session, user_id, band_id)
            if row is None:
                return None
            for key, value in _values(draft).items():
                setattr(row, key, value)
            row.updated_at = func.now()
            session.flush()
            return _band(row)

    def delete_band(self, user_id: UUID, band_id: UUID) -> bool:
        """Deleting the active band activates the oldest remaining one."""
        with Session(self.engine) as session, session.begin():
            row = self._owned(session, user_id, band_id)
            if row is None:
                return False
            was_active = row.is_active
            session.execute(delete(StoredEnsemble).where(StoredEnsemble.id == band_id))
            if was_active:
                oldest = session.scalars(select(StoredEnsemble).where(StoredEnsemble.user_id == user_id)
                                         .order_by(StoredEnsemble.created_at).limit(1)).first()
                if oldest is not None:
                    oldest.is_active = True
            return True

    def activate_band(self, user_id: UUID, band_id: UUID) -> Optional[Band]:
        with Session(self.engine) as session, session.begin():
            row = self._owned(session, user_id, band_id)
            if row is None:
                return None
            session.execute(update(StoredEnsemble).where(StoredEnsemble.user_id == user_id, StoredEnsemble.id != band_id)
                            .values(is_active=False))
            session.flush()
            row.is_active = True
            session.flush()
            return _band(row)

    def list_musicians(self, user_id: UUID, band_id: UUID) -> Optional[list[BandMusician]]:
        with Session(self.engine) as session:
            if self._owned(session, user_id, band_id) is None:
                return None
            rows = session.scalars(select(StoredBandMusician).where(StoredBandMusician.ensemble_id == band_id)
                                   .order_by(StoredBandMusician.instrument, StoredBandMusician.part_number,
                                             StoredBandMusician.email)).all()
            return [_musician(row) for row in rows]

    def add_musician(self, user_id: UUID, band_id: UUID, email: str, instrument: str,
                     part_number: Optional[int]) -> Optional[BandMusician]:
        """None for another user's band; MusicianAlreadyInBand when the email is in it already."""
        try:
            with Session(self.engine) as session, session.begin():
                if self._owned(session, user_id, band_id) is None:
                    return None
                row = StoredBandMusician(id=uuid4(), ensemble_id=band_id, email=email.strip().lower(), instrument=instrument,
                                         part_number=part_number)
                session.add(row)
                session.flush()
                return _musician(row)
        except IntegrityError:
            raise MusicianAlreadyInBand(email) from None

    def remove_musician(self, user_id: UUID, band_id: UUID, musician_id: UUID) -> bool:
        with Session(self.engine) as session, session.begin():
            if self._owned(session, user_id, band_id) is None:
                return False
            removed = session.execute(delete(StoredBandMusician).where(StoredBandMusician.id == musician_id,
                                                                       StoredBandMusician.ensemble_id == band_id))
            return removed.rowcount > 0

    def memberships(self, email: str) -> list[Membership]:
        """The bands an email is invited to, oldest invitation first."""
        with Session(self.engine) as session:
            rows = session.execute(select(StoredBandMusician, StoredEnsemble.name)
                                   .join(StoredEnsemble, StoredEnsemble.id == StoredBandMusician.ensemble_id)
                                   .where(StoredBandMusician.email == email.strip().lower())
                                   .order_by(StoredBandMusician.created_at)).all()
            return [Membership(row.ensemble_id, name, row.instrument, row.part_number) for row, name in rows]

    @staticmethod
    def _coming(columns, email: str, today: date):
        """The coming concerts of the bands an email is in, as (membership, band, concert); a concert without a band is
        the director's active band's."""
        from backend.infrastructure.concert_repository import StoredConcert   # they import this module
        return (select(*columns).select_from(StoredBandMusician)
                .join(StoredEnsemble, StoredEnsemble.id == StoredBandMusician.ensemble_id)
                # A concert without a band is played by the director's active band.
                .join(StoredConcert, or_(StoredConcert.band_id == StoredEnsemble.id,
                                         and_(StoredConcert.band_id.is_(None), StoredEnsemble.is_active)))
                .where(StoredBandMusician.email == email.strip().lower(), StoredConcert.scheduled_on >= today,
                       StoredConcert.user_id == StoredEnsemble.user_id))

    def _musician_concerts(self, session: Session, email: str, today: date):
        """(membership, band, concert) of each coming concert of the bands an email is in, soonest first."""
        from backend.infrastructure.concert_repository import StoredConcert
        return session.execute(self._coming((StoredBandMusician, StoredEnsemble, StoredConcert), email, today)
                               .order_by(StoredConcert.scheduled_on, StoredConcert.starts_at, StoredConcert.title)).all()

    def musician_concerts(self, email: str, today: date) -> list[MusicianConcert]:
        """The coming concerts of the musician's bands, soonest first, with the works of the director's that still exist.

        Four reads whatever the programme (2026-12-29): with 40 musicians opening the page at once on Render's tenth of a
        CPU, one read per work took seconds. Of each analysis only what the musician's page uses travels: its parts and
        its critical passages and the percussion distribution, not the whole result."""
        from backend.infrastructure.analysis_repository import StoredAnalysis
        from backend.infrastructure.library_repository import StoredWork
        with Session(self.engine) as session:
            rows = self._musician_concerts(session, email, today)
            if not rows:
                return []
            wanted = {UUID(str(raw)) for _, _, concert in rows for raw in concert.work_ids}
            works = {work_id: (title, owner) for work_id, title, owner in session.execute(
                select(StoredWork.id, StoredWork.title, StoredWork.user_id).where(StoredWork.id.in_(wanted)))}
            latest = session.execute(
                select(StoredAnalysis.work_id, StoredAnalysis.user_id, StoredAnalysis.result['instruments'],
                       StoredAnalysis.result['difficulty']['critical_passages'], StoredAnalysis.result['percussion'])
                .where(StoredAnalysis.work_id.in_(works))
                .order_by(StoredAnalysis.work_id, StoredAnalysis.user_id, StoredAnalysis.created_at.desc())
                .distinct(StoredAnalysis.work_id, StoredAnalysis.user_id)).all()
            results = {(work_id, owner): {"instruments": instruments, "difficulty": {"critical_passages": passages},
                                          **({"percussion": percussion} if percussion is not None else {})}
                       for work_id, owner, instruments, passages, percussion in latest}
            musicians = {musician.id for musician, _, _ in rows}
            marks: dict = {musician: {} for musician in musicians}
            for row in session.scalars(select(StoredPassageMark).where(StoredPassageMark.musician_id.in_(musicians))):
                marks[row.musician_id][(row.work_id, row.part, row.measure_range)] = row.status
            found = []
            for musician, band, concert in rows:
                programme = []
                for raw in concert.work_ids:
                    work_id = UUID(str(raw))
                    title, owner = works.get(work_id, (None, None))
                    if owner is None or owner != band.user_id:
                        continue
                    programme.append((work_id, title, results.get((work_id, owner))))
                found.append(MusicianConcert(concert.id, concert.title, concert.scheduled_on, concert.starts_at, concert.place,
                                             band.name, musician.instrument, musician.part_number, tuple(programme), musician.id,
                                             marks[musician.id]))
        return found

    def musician_work_source(self, email: str, concert_id: UUID, work_id: UUID, today: date) -> Optional[tuple[UUID, str]]:
        """The director whose work it is and the work's fingerprint, when it is in the programme of a coming concert of
        the musician's bands. One read (2026-12-29): with the fingerprint, a score the browser has is not read again."""
        from backend.infrastructure.concert_repository import StoredConcert
        from backend.infrastructure.library_repository import StoredWork
        with Session(self.engine) as session:
            found = session.execute(self._coming((StoredEnsemble.user_id, StoredWork.source_sha256), email, today)
                                    .join(StoredWork, and_(StoredWork.id == work_id, StoredWork.user_id == StoredEnsemble.user_id))
                                    .where(StoredConcert.id == concert_id, StoredConcert.work_ids.contains([str(work_id)]))
                                    .limit(1)).first()
        return (found[0], found[1]) if found else None

    def save_mark(self, musician_id: UUID, work_id: UUID, part: str, measure_range: str, status: Optional[str]) -> None:
        """Marks a passage (the route checked it is the musician's), or unmarks it with None."""
        with Session(self.engine) as session, session.begin():
            where = (StoredPassageMark.musician_id == musician_id, StoredPassageMark.work_id == work_id,
                     StoredPassageMark.part == part, StoredPassageMark.measure_range == measure_range)
            if status is None:
                session.execute(delete(StoredPassageMark).where(*where))
                return
            session.execute(insert(StoredPassageMark).values(id=uuid4(), musician_id=musician_id, work_id=work_id, part=part,
                                                             measure_range=measure_range, status=status)
                            .on_conflict_do_update(constraint='uq_passage_marks_passage',
                                                   set_={"status": status, "updated_at": func.now()}))

    def director_marks(self, user_id: UUID, today: date) -> list[PassageMark]:
        """The marks of the musicians of the director's bands on the works of the director's coming concerts."""
        from backend.infrastructure.concert_repository import StoredConcert
        from backend.infrastructure.library_repository import StoredWork
        with Session(self.engine) as session:
            programmed = {str(work) for works in session.scalars(select(StoredConcert.work_ids).where(
                StoredConcert.user_id == user_id, StoredConcert.scheduled_on >= today)) for work in works}
            rows = session.execute(select(StoredPassageMark, StoredBandMusician, StoredWork.title)
                                   .join(StoredBandMusician, StoredBandMusician.id == StoredPassageMark.musician_id)
                                   .join(StoredEnsemble, StoredEnsemble.id == StoredBandMusician.ensemble_id)
                                   .join(StoredWork, StoredWork.id == StoredPassageMark.work_id)
                                   .where(StoredEnsemble.user_id == user_id, StoredWork.user_id == user_id)
                                   .order_by(StoredWork.title, StoredPassageMark.part, StoredPassageMark.measure_range,
                                             StoredBandMusician.instrument, StoredBandMusician.part_number)).all()
            return [PassageMark(mark.work_id, title, mark.part, mark.measure_range, musician.instrument, musician.part_number,
                                mark.status) for mark, musician, title in rows if str(mark.work_id) in programmed]
