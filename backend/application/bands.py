"""Bands of each director (decided 2026-10-06): several fixed templates, one of them
active, each with its locality, rehearsal days, full instrumentation and a level per section.
Records and repository port only."""
from dataclasses import dataclass, field
from datetime import date
from typing import Optional, Protocol
from uuid import UUID

# Sections that get a level: the subsections of the ensemble rehearsal.
SECTION_GROUPS = ("flutes", "double_reeds", "clarinets", "saxophones", "high_brass", "low_voices", "percussion",
                  "strings_rhythm")
DEFAULT_BAND_NAME = "Mi banda"


class UnknownBand(ValueError):
    """A band that does not exist or belongs to another user."""


@dataclass(frozen=True)
class BandDraft:
    name: str
    locality: Optional[str] = None
    place: Optional[str] = None
    # 0 = Monday … 6 = Sunday.
    rehearsal_weekdays: tuple[int, ...] = ()
    rehearsal_time: Optional[str] = None
    rehearsal_minutes: Optional[int] = None
    # Musicians per instrument (catalog id, or "percussion" for all the percussionists).
    profile: dict = field(default_factory=dict)
    # Level 1-6 per section, on the grade rubric.
    section_levels: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Band:
    id: UUID
    draft: BandDraft
    active: bool


class MusicianAlreadyInBand(ValueError):
    """The band has a musician with that email already."""


@dataclass(frozen=True)
class BandMusician:
    """A musician of the band with an account (2026-12-02): invited by the email of their account, with their instrument of
    the band's template (catalog id) and part number, if any (clarinet 2)."""
    id: UUID
    email: str
    instrument: str
    part_number: Optional[int] = None


@dataclass(frozen=True)
class Membership:
    """A band the signed-in musician is in, as they see it: no emails."""
    band_id: UUID
    band: str
    instrument: str
    part_number: Optional[int] = None


@dataclass(frozen=True)
class MusicianConcert:
    """A coming concert of a band the musician is in, with the works of its programme: (id, title, the director's last
    analysis of it or None) in concert order."""
    concert_id: UUID
    title: str
    date: date
    time: Optional[str]
    place: Optional[str]
    band: str
    instrument: str
    part_number: Optional[int]
    works: tuple[tuple[UUID, str, Optional[dict]], ...]
    musician_id: Optional[UUID] = None
    # (work, part, measure range) → «ready» or «hard»: how the musician is doing with each passage (2026-12-02).
    marks: dict = field(default_factory=dict)


MARK_STATUSES = ("ready", "hard")


@dataclass(frozen=True)
class PassageMark:
    """A mark of a musician of the director's bands, as the director sees it: by instrument, never by email."""
    work_id: UUID
    work: str
    part: str
    measure_range: str
    instrument: str
    part_number: Optional[int]
    status: str


class BandRepository(Protocol):
    def list_bands(self, user_id: UUID) -> list[Band]: ...
    def get_band(self, user_id: UUID, band_id: UUID) -> Optional[Band]: ...
    def create_band(self, user_id: UUID, draft: BandDraft) -> Band: ...
    def update_band(self, user_id: UUID, band_id: UUID, draft: BandDraft) -> Optional[Band]: ...
    def delete_band(self, user_id: UUID, band_id: UUID) -> bool: ...
    def activate_band(self, user_id: UUID, band_id: UUID) -> Optional[Band]: ...
    def list_musicians(self, user_id: UUID, band_id: UUID) -> Optional[list[BandMusician]]: ...
    def add_musician(self, user_id: UUID, band_id: UUID, email: str, instrument: str,
                     part_number: Optional[int]) -> Optional[BandMusician]: ...
    def remove_musician(self, user_id: UUID, band_id: UUID, musician_id: UUID) -> bool: ...
    def memberships(self, email: str) -> list[Membership]: ...
    def musician_concerts(self, email: str, today: date) -> list[MusicianConcert]: ...
    def musician_work_source(self, email: str, concert_id: UUID, work_id: UUID, today: date) -> Optional[tuple[UUID, str]]: ...
    def save_mark(self, musician_id: UUID, work_id: UUID, part: str, measure_range: str, status: Optional[str]) -> None: ...
    def director_marks(self, user_id: UUID, today: date) -> list[PassageMark]: ...
