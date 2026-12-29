"""PDF scores (decided 2026-10-27): an import keeps its PDFs until the reader in GitHub Actions sends the
work back, and says how far the reading got. Ports only: PostgreSQL (backend/infrastructure/pdf_import_repository.py)
and GitHub (backend/infrastructure/omr_dispatcher.py) live in the infrastructure."""
from __future__ import annotations

import hashlib
import logging
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional, Protocol
from uuid import UUID

# waiting → queued → preparing → reading → joining → analysing → done, or failed at any step.
FINISHED = ("done", "failed")
# Sent to GitHub and not yet back (2026-12-29): GitHub keeps one reading running and one waiting, and cancels the waiting
# one when a third arrives, so ScoreMaster sends the next reading only when none of these is left.
IN_GITHUB = ("queued", "preparing", "reading", "joining")
# A reading that stopped telling its progress, or an analysis that never ended, is given up. A reading waiting its turn
# in ScoreMaster is never given up: it has nothing to tell until it is sent.
STALLED = {"queued": timedelta(minutes=30), "preparing": timedelta(minutes=30), "reading": timedelta(minutes=30),
           "joining": timedelta(minutes=30), "analysing": timedelta(minutes=15)}
STALLED_ERROR = {status: "El lector de PDF no respondió a tiempo. Vuelve a intentarlo." for status in IN_GITHUB}
STALLED_ERROR["analysing"] = "No se pudo analizar la obra leída. Vuelve a subir el PDF."
NOT_STARTED = "No se pudo poner en marcha el lector de PDF. Vuelve a subir el PDF."
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PdfImport:
    id: UUID
    user_id: UUID
    kind: str
    title: str
    status: str
    pages_done: int
    pages_total: int
    error: Optional[str]
    work_id: Optional[UUID]
    band_profile: dict
    total_minutes: int
    updated_at: Optional[datetime] = None


# Goes up when repair_pdf_works does something new; a new reading arrives with every repair made.
REPAIRS_VERSION = 1


class PdfImportRepository(Protocol):
    # A new import waits its turn, without a token (2026-12-29).
    def create(self, user_id: UUID, kind: str, title: str, files: list[tuple[str, bytes]], band_profile: dict,
               total_minutes: int) -> PdfImport: ...
    # The owner's import; another user's is None, as a missing one.
    def for_owner(self, user_id: UUID, import_id: UUID) -> Optional[PdfImport]: ...
    # The reader's view: the import whose token matches while it is still being read.
    def for_reader(self, import_id: UUID, token_sha256: str) -> Optional[PdfImport]: ...
    def file(self, import_id: UUID, position: int) -> Optional[tuple[str, bytes]]: ...
    def file_names(self, import_id: UUID) -> list[str]: ...
    # The queue (2026-12-29), for every account: the readings in GitHub, the oldest waiting one taken with its new token
    # while none is in GitHub (one at a time, even with two requests at once), and how many go before a waiting one.
    def in_github(self) -> list[PdfImport]: ...
    def take_next(self, token_sha256: str) -> Optional[PdfImport]: ...
    def ahead(self, import_id: UUID) -> int: ...
    def progress(self, import_id: UUID, pages_done: int, pages_total: int, status: str = "reading") -> None: ...
    # A page read by a helping machine of the reader, kept until the work arrives or the reading fails (2026-11-21).
    def save_page(self, import_id: UUID, file_number: int, page_number: int, musicxml: bytes) -> None: ...
    def page(self, import_id: UUID, file_number: int, page_number: int) -> Optional[bytes]: ...
    # The reader's MusicXML: the PDFs and the token go; the work is analysed next.
    def received(self, import_id: UUID, musicxml: bytes) -> None: ...
    def musicxml(self, import_id: UUID) -> Optional[bytes]: ...
    def done(self, import_id: UUID, work_id: UUID) -> None: ...
    def failed(self, import_id: UUID, error: str) -> None: ...

    def to_repair(self) -> list[tuple[UUID, UUID, str]]:
        """Works read from a PDF that have not been through the current repairs."""
    def repaired(self, work_id: UUID) -> None: ...
    def read_before(self, moment: datetime) -> list[tuple[UUID, UUID, str]]:
        """(owner, work, kind) of the imports that became a work before that moment."""


class OmrDispatcher(Protocol):
    """Starts the reader with a job: kind, title, the PDFs' addresses, the callback and the one-time token."""
    def dispatch(self, payload: dict) -> None: ...


def stalled(found: PdfImport, now: Optional[datetime] = None) -> bool:
    limit = STALLED.get(found.status)
    return bool(limit and found.updated_at and (now or datetime.now(timezone.utc)) - found.updated_at > limit)


def start_next(imports: PdfImportRepository, dispatcher: OmrDispatcher, base_url: str) -> Optional[UUID]:
    """Sends the next waiting reading to GitHub when none is there, after giving up the ones that stopped telling: their
    owners may never come back to look at them. Returns the reading GitHub refused, which then fails, or None."""
    for found in imports.in_github():
        if stalled(found):
            imports.failed(found.id, STALLED_ERROR[found.status])
    token = secrets.token_urlsafe(32)
    taken = imports.take_next(hashlib.sha256(token.encode()).hexdigest())
    if taken is None:
        return None
    callback = f"{base_url.rstrip('/')}/omr/imports/{taken.id}"
    try:
        dispatcher.dispatch({"kind": taken.kind, "title": taken.title, "token": token, "callback": callback,
                             "files": [{"name": name, "url": f"{callback}/files/{position}"}
                                       for position, name in enumerate(imports.file_names(taken.id))]})
    except Exception:
        logger.warning("No se pudo poner en marcha el lector de PDF.", exc_info=True)
        imports.failed(taken.id, NOT_STARTED)
        return taken.id
    return None
