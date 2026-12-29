"""PDF imports in PostgreSQL (decided 2026-10-27). The one-time token is kept only as its sha256 and is
forgotten, with the PDFs, as soon as the reader sends its result."""
from datetime import datetime
from typing import Optional
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKey, Integer, LargeBinary, String, delete, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID, insert
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Mapped, Session, mapped_column

from backend.application.pdf_imports import FINISHED, IN_GITHUB, REPAIRS_VERSION, PdfImport
from backend.infrastructure.analysis_repository import Base


# The queue of readings, one for the whole app (2026-12-29).
QUEUE_LOCK = 1812


class StoredPdfImport(Base):
    __tablename__ = 'pdf_imports'
    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey('users.id', ondelete='CASCADE'), nullable=False,
                                          index=True)
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default='queued')
    token_sha256: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    pages_done: Mapped[int] = mapped_column(Integer, nullable=False, server_default='0')
    pages_total: Mapped[int] = mapped_column(Integer, nullable=False, server_default='0')
    error: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    # deferred: the progress of a reading is polled every 4 seconds, and this is up to 12 MB (2026-11-06).
    musicxml: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True, deferred=True)
    band_profile: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    total_minutes: Mapped[int] = mapped_column(Integer, nullable=False, server_default='60')
    work_id: Mapped[Optional[UUID]] = mapped_column(PGUUID(as_uuid=True), ForeignKey('works.id', ondelete='SET NULL'),
                                                    nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    repaired_version: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class StoredPdfImportFile(Base):
    __tablename__ = 'pdf_import_files'
    import_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey('pdf_imports.id', ondelete='CASCADE'),
                                            primary_key=True)
    position: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    content: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)


class StoredPdfImportPage(Base):
    """A page read by a helping machine of the reader, until the main one joins the work (2026-11-21)."""
    __tablename__ = 'pdf_import_pages'
    import_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey('pdf_imports.id', ondelete='CASCADE'),
                                            primary_key=True)
    file_number: Mapped[int] = mapped_column(Integer, primary_key=True)
    page_number: Mapped[int] = mapped_column(Integer, primary_key=True)
    musicxml: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)


def _import(row: StoredPdfImport) -> PdfImport:
    return PdfImport(row.id, row.user_id, row.kind, row.title, row.status, row.pages_done, row.pages_total, row.error,
                     row.work_id, dict(row.band_profile or {}), row.total_minutes, row.updated_at)


class PostgresPdfImportRepository:
    def __init__(self, engine: Engine):
        self.engine = engine

    def create(self, user_id: UUID, kind: str, title: str, files: list[tuple[str, bytes]], band_profile: dict,
               total_minutes: int) -> PdfImport:
        row = StoredPdfImport(id=uuid4(), user_id=user_id, kind=kind, title=title[:200], status='waiting',
                              band_profile=band_profile, total_minutes=total_minutes)
        with Session(self.engine, expire_on_commit=False) as session, session.begin():
            session.add(row)
            session.flush()
            session.add_all(StoredPdfImportFile(import_id=row.id, position=position, name=name[:255], content=content)
                            for position, (name, content) in enumerate(files))
        return self.for_owner(user_id, row.id)

    def for_owner(self, user_id: UUID, import_id: UUID) -> Optional[PdfImport]:
        with Session(self.engine) as session:
            row = session.scalars(select(StoredPdfImport).where(StoredPdfImport.id == import_id,
                                                                StoredPdfImport.user_id == user_id)).first()
            return _import(row) if row else None

    def for_reader(self, import_id: UUID, token_sha256: str) -> Optional[PdfImport]:
        with Session(self.engine) as session:
            row = session.scalars(select(StoredPdfImport).where(StoredPdfImport.id == import_id,
                                                                StoredPdfImport.token_sha256 == token_sha256,
                                                                StoredPdfImport.status.not_in(FINISHED))).first()
            return _import(row) if row else None

    def file(self, import_id: UUID, position: int) -> Optional[tuple[str, bytes]]:
        with Session(self.engine) as session:
            row = session.execute(select(StoredPdfImportFile.name, StoredPdfImportFile.content).where(
                StoredPdfImportFile.import_id == import_id, StoredPdfImportFile.position == position)).first()
            return (row.name, bytes(row.content)) if row else None

    def file_names(self, import_id: UUID) -> list[str]:
        with Session(self.engine) as session:
            return list(session.scalars(select(StoredPdfImportFile.name).where(StoredPdfImportFile.import_id == import_id)
                                        .order_by(StoredPdfImportFile.position)))

    def in_github(self) -> list[PdfImport]:
        with Session(self.engine) as session:
            return [_import(row) for row in session.scalars(select(StoredPdfImport)
                                                            .where(StoredPdfImport.status.in_(IN_GITHUB)))]

    def take_next(self, token_sha256: str) -> Optional[PdfImport]:
        with Session(self.engine, expire_on_commit=False) as session, session.begin():
            # Two requests at once (an upload and a poll) never send two readings: the second waits for the first here.
            session.execute(select(func.pg_advisory_xact_lock(QUEUE_LOCK)))
            if session.scalar(select(StoredPdfImport.id).where(StoredPdfImport.status.in_(IN_GITHUB)).limit(1)):
                return None
            row = session.scalars(select(StoredPdfImport).where(StoredPdfImport.status == 'waiting')
                                  .order_by(StoredPdfImport.created_at, StoredPdfImport.id).limit(1)).first()
            if row is None:
                return None
            row.status, row.token_sha256, row.updated_at = 'queued', token_sha256, func.now()
            session.flush()
            session.refresh(row)
            return _import(row)

    def ahead(self, import_id: UUID) -> int:
        with Session(self.engine) as session:
            created = select(StoredPdfImport.created_at).where(StoredPdfImport.id == import_id).scalar_subquery()
            return session.scalar(select(func.count()).select_from(StoredPdfImport).where(
                StoredPdfImport.id != import_id,
                or_(StoredPdfImport.status.in_(IN_GITHUB),
                    (StoredPdfImport.status == 'waiting') & (StoredPdfImport.created_at <= created)))) or 0

    def _update(self, import_id: UUID, **values) -> None:
        with Session(self.engine) as session, session.begin():
            session.execute(update(StoredPdfImport).where(StoredPdfImport.id == import_id)
                            .values(**values, updated_at=func.now()))

    def save_page(self, import_id: UUID, file_number: int, page_number: int, musicxml: bytes) -> None:
        with Session(self.engine) as session, session.begin():
            session.execute(insert(StoredPdfImportPage).values(
                import_id=import_id, file_number=file_number, page_number=page_number, musicxml=musicxml)
                .on_conflict_do_update(index_elements=['import_id', 'file_number', 'page_number'],
                                       set_={'musicxml': musicxml}))

    def page(self, import_id: UUID, file_number: int, page_number: int) -> Optional[bytes]:
        with Session(self.engine) as session:
            content = session.scalar(select(StoredPdfImportPage.musicxml).where(
                StoredPdfImportPage.import_id == import_id, StoredPdfImportPage.file_number == file_number,
                StoredPdfImportPage.page_number == page_number))
            return bytes(content) if content is not None else None

    def progress(self, import_id: UUID, pages_done: int, pages_total: int, status: str = "reading") -> None:
        self._update(import_id, status=status, pages_done=pages_done, pages_total=pages_total)

    def received(self, import_id: UUID, musicxml: bytes) -> None:
        with Session(self.engine) as session, session.begin():
            session.execute(delete(StoredPdfImportFile).where(StoredPdfImportFile.import_id == import_id))
            session.execute(delete(StoredPdfImportPage).where(StoredPdfImportPage.import_id == import_id))
            session.execute(update(StoredPdfImport).where(StoredPdfImport.id == import_id).values(
                status='analysing', musicxml=musicxml, token_sha256=None, updated_at=func.now()))

    def musicxml(self, import_id: UUID) -> Optional[bytes]:
        with Session(self.engine) as session:
            content = session.scalar(select(StoredPdfImport.musicxml).where(StoredPdfImport.id == import_id))
            return bytes(content) if content is not None else None

    def done(self, import_id: UUID, work_id: UUID) -> None:
        self._update(import_id, status='done', work_id=work_id, musicxml=None, repaired_version=REPAIRS_VERSION)

    def failed(self, import_id: UUID, error: str) -> None:
        with Session(self.engine) as session, session.begin():
            session.execute(delete(StoredPdfImportFile).where(StoredPdfImportFile.import_id == import_id))
            session.execute(delete(StoredPdfImportPage).where(StoredPdfImportPage.import_id == import_id))
            session.execute(update(StoredPdfImport).where(StoredPdfImport.id == import_id).values(
                status='failed', error=error[:300], token_sha256=None, musicxml=None, updated_at=func.now()))

    def to_repair(self) -> list[tuple[UUID, UUID, str]]:
        with Session(self.engine) as session:
            rows = session.execute(select(StoredPdfImport.user_id, StoredPdfImport.work_id, StoredPdfImport.kind)
                                   .where(StoredPdfImport.status == 'done', StoredPdfImport.work_id.is_not(None),
                                          or_(StoredPdfImport.repaired_version.is_(None),
                                              StoredPdfImport.repaired_version < REPAIRS_VERSION))).all()
        return [(row.user_id, row.work_id, row.kind) for row in rows]

    def repaired(self, work_id: UUID) -> None:
        """Without touching updated_at: read_before tells by it when the work was read."""
        with Session(self.engine) as session, session.begin():
            session.execute(update(StoredPdfImport).where(StoredPdfImport.work_id == work_id)
                            .values(repaired_version=REPAIRS_VERSION))

    def read_before(self, moment: datetime) -> list[tuple[UUID, UUID, str]]:
        with Session(self.engine) as session:
            rows = session.execute(select(StoredPdfImport.user_id, StoredPdfImport.work_id, StoredPdfImport.kind)
                                   .where(StoredPdfImport.status == 'done', StoredPdfImport.work_id.is_not(None),
                                          StoredPdfImport.updated_at < moment)).all()
        return [(row.user_id, row.work_id, row.kind) for row in rows]
