"""Bands of the signed-in director: several fixed templates, one active. Every query is scoped to the
owner: another user's band answers 404."""
from datetime import date
from hashlib import sha256
import logging
import os
from typing import Literal, Optional
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, field_validator

from backend.application.accounts import User
from backend.application.auth import EMAIL
from backend.application.library import LibraryRepository
from backend.application.musician_parts import musician_work
from backend.application.bands import SECTION_GROUPS, Band, BandDraft, BandMusician, BandRepository, MusicianAlreadyInBand
from backend.application.mail import Mailer
from backend.app.dependencies import (authenticated_user, get_band_repository, get_library_repository, get_mailer,
                                      invitation_email)
from backend.app.i18n import language
from backend.app.library_routes import valid_band_profile

router = APIRouter()
NOT_FOUND = "La banda no existe."
MUSICIAN_NOT_FOUND = "Ese músico no está en la banda."


class BandIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    locality: Optional[str] = Field(None, max_length=200)
    place: Optional[str] = Field(None, max_length=200)
    rehearsal_weekdays: list[int] = Field(default_factory=list, max_length=7)
    rehearsal_time: Optional[str] = Field(None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    rehearsal_minutes: Optional[int] = Field(None, ge=10, le=600)
    profile: dict = Field(default_factory=dict)
    section_levels: dict = Field(default_factory=dict)

    @field_validator("rehearsal_weekdays")
    @classmethod
    def weekdays(cls, value: list[int]) -> list[int]:
        if any(day not in range(7) for day in value):
            raise ValueError("Los días de ensayo van de 0 (lunes) a 6 (domingo).")
        return sorted(set(value))

    @field_validator("profile")
    @classmethod
    def template(cls, value: dict) -> dict:
        if not valid_band_profile(value):
            raise ValueError("La plantilla debe indicar músicos (0–1000) por instrumento.")
        return value

    @field_validator("section_levels")
    @classmethod
    def levels(cls, value: dict) -> dict:
        if any(key not in SECTION_GROUPS or type(level) is not int or not 1 <= level <= 6 for key, level in value.items()):
            raise ValueError("El nivel de cada sección va de 1 a 6.")
        return value

    def draft(self) -> BandDraft:
        return BandDraft(self.name.strip(), self.locality or None, self.place or None, tuple(self.rehearsal_weekdays),
                         self.rehearsal_time, self.rehearsal_minutes, self.profile, self.section_levels)


def _band_id(value: str) -> UUID:
    try:
        return UUID(value)
    except ValueError:
        raise HTTPException(status_code=404, detail=NOT_FOUND) from None


def _public(band: Band) -> dict:
    draft = band.draft
    return {"id": str(band.id), "name": draft.name, "locality": draft.locality, "place": draft.place,
            "rehearsal_weekdays": list(draft.rehearsal_weekdays), "rehearsal_time": draft.rehearsal_time,
            "rehearsal_minutes": draft.rehearsal_minutes, "profile": draft.profile, "section_levels": draft.section_levels,
            "active": band.active}


def _found(band: Optional[Band]) -> dict:
    if band is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    return _public(band)


@router.get("/bands")
def list_bands(user: User = Depends(authenticated_user), bands: BandRepository = Depends(get_band_repository)):
    return {"bands": [_public(band) for band in bands.list_bands(user.id)]}


@router.post("/bands", status_code=201)
def create_band(body: BandIn, user: User = Depends(authenticated_user), bands: BandRepository = Depends(get_band_repository)):
    return _public(bands.create_band(user.id, body.draft()))


@router.get("/bands/{band_id}")
def get_band(band_id: str, user: User = Depends(authenticated_user), bands: BandRepository = Depends(get_band_repository)):
    return _found(bands.get_band(user.id, _band_id(band_id)))


@router.put("/bands/{band_id}")
def update_band(band_id: str, body: BandIn, user: User = Depends(authenticated_user),
                bands: BandRepository = Depends(get_band_repository)):
    return _found(bands.update_band(user.id, _band_id(band_id), body.draft()))


@router.post("/bands/{band_id}/activate")
def activate_band(band_id: str, user: User = Depends(authenticated_user), bands: BandRepository = Depends(get_band_repository)):
    """The active band is the template of the analyses and BandFit."""
    return _found(bands.activate_band(user.id, _band_id(band_id)))


@router.delete("/bands/{band_id}", status_code=204)
def delete_band(band_id: str, user: User = Depends(authenticated_user), bands: BandRepository = Depends(get_band_repository)):
    if not bands.delete_band(user.id, _band_id(band_id)):
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    return Response(status_code=204)


# --- musicians with an account (2026-12-02) ------------------------------------------------------------------------------
class MusicianIn(BaseModel):
    email: str = Field(max_length=254)
    instrument: str = Field(min_length=1, max_length=80)
    part_number: Optional[int] = Field(None, ge=1, le=12)

    @field_validator("email")
    @classmethod
    def address(cls, value: str) -> str:
        value = value.strip().lower()
        if not EMAIL.match(value):
            raise ValueError("Indica un email válido.")
        return value


# The invitation, in the language of the interface it was made from.
INVITED_EMAIL = {
    "es": ("ScoreMaster: te han añadido a {band}",
           "Hola:\n\nTe han añadido como músico de {band} en ScoreMaster. Entra con este email para ver los pasajes de tu "
           "instrumento en las obras de los próximos conciertos:\n\n{link}\n\nSi no tienes cuenta, regístrate con este mismo "
           "email. Si no esperabas este correo, ignóralo.\n"),
    "en": ("ScoreMaster: you have been added to {band}",
           "Hello,\n\nYou have been added as a musician of {band} on ScoreMaster. Sign in with this email to see the passages "
           "of your instrument in the works of the coming concerts:\n\n{link}\n\nIf you have no account, register with this "
           "same email. If you did not expect this email, ignore it.\n"),
}


def _send_invitation(mailer: Mailer, to: str, band: str, base_url: str, lang: str) -> None:
    subject, text = INVITED_EMAIL[lang]
    try:
        mailer.send(to, subject.format(band=band), text.format(band=band, link=base_url))
    except Exception:
        logging.getLogger("uvicorn.error").warning("No se pudo enviar el aviso al músico.", exc_info=True)


def _musician(found: BandMusician) -> dict:
    return {"id": str(found.id), "email": found.email, "instrument": found.instrument, "part_number": found.part_number}


@router.get("/bands/{band_id}/musicians")
def list_musicians(band_id: str, user: User = Depends(authenticated_user), bands: BandRepository = Depends(get_band_repository)):
    found = bands.list_musicians(user.id, _band_id(band_id))
    if found is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    return {"musicians": [_musician(item) for item in found]}


@router.post("/bands/{band_id}/musicians", status_code=201)
def add_musician(band_id: str, body: MusicianIn, request: Request, tasks: BackgroundTasks,
                 user: User = Depends(authenticated_user), bands: BandRepository = Depends(get_band_repository),
                 mailer: Optional[Mailer] = Depends(get_mailer)):
    """A musician of the band by the email of their account, with an instrument of the band's template; they are told by
    email when mail is set up."""
    band = bands.get_band(user.id, _band_id(band_id))
    if band is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    if body.instrument not in band.draft.profile:
        raise HTTPException(status_code=422, detail="Elige un instrumento de la plantilla de la banda.")
    try:
        added = bands.add_musician(user.id, band.id, body.email, body.instrument, body.part_number)
    except MusicianAlreadyInBand:
        raise HTTPException(status_code=409, detail="Ese email ya está en la banda.") from None
    if added is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    # A director who plays in their own band needs no notice.
    if mailer is not None and added.email != user.email.strip().lower():
        base_url = os.environ.get("APP_BASE_URL") or str(request.base_url)
        tasks.add_task(_send_invitation, mailer, added.email, band.draft.name, base_url,
                       language(request.headers.get("accept-language")))
    return _musician(added)


@router.delete("/bands/{band_id}/musicians/{musician_id}", status_code=204)
def remove_musician(band_id: str, musician_id: str, user: User = Depends(authenticated_user),
                    bands: BandRepository = Depends(get_band_repository)):
    try:
        musician = UUID(musician_id)
    except ValueError:
        raise HTTPException(status_code=404, detail=MUSICIAN_NOT_FOUND) from None
    if not bands.remove_musician(user.id, _band_id(band_id), musician):
        raise HTTPException(status_code=404, detail=MUSICIAN_NOT_FOUND)
    return Response(status_code=204)


@router.get("/me/bands")
def my_bands(user: User = Depends(authenticated_user), bands: BandRepository = Depends(get_band_repository)):
    """The bands the signed-in musician is in: none until the email is confirmed (in production), as with the campaigns."""
    email = invitation_email(user)
    return {"bands": [{"band_id": str(item.band_id), "band": item.band, "instrument": item.instrument,
                       "part_number": item.part_number} for item in (bands.memberships(email) if email else [])]}


# --- what a musician sees (2026-12-02) -----------------------------------------------------------------------------------
WORK_NOT_FOUND = "La obra no está en tus próximos conciertos."
PASSAGE_NOT_FOUND = "Ese pasaje no es de tu parte en tus próximos conciertos."


@router.get("/me/concerts")
def my_concerts(user: User = Depends(authenticated_user), bands: BandRepository = Depends(get_band_repository)):
    """The coming concerts of the musician's bands; in each work, the parts of their instrument and part number and the
    critical passages of those parts, from the director's analysis."""
    email = invitation_email(user)
    found = bands.musician_concerts(email, date.today()) if email else []
    return {"concerts": [{
        "concert_id": str(item.concert_id), "title": item.title, "date": item.date.isoformat(), "time": item.time,
        "place": item.place, "band": item.band, "instrument": item.instrument, "part_number": item.part_number,
        "works": [_musician_work(item, work_id, title, result) for work_id, title, result in item.works]} for item in found]}


def _musician_work(item, work_id, title, result) -> dict:
    """A work of the programme as the musician sees it: their parts, and their passages with how they are doing."""
    mine = musician_work(result or {}, item.instrument, item.part_number)
    passages = [{**passage, "status": item.marks.get((work_id, passage["part"], passage["measure_range"]))}
                for passage in mine["passages"]]
    found = {"work_id": str(work_id), "title": title, "parts": mine["parts"], "passages": passages}
    return {**found, "percussion": mine["percussion"]} if "percussion" in mine else found


@router.get("/me/concerts/{concert_id}/works/{work_id}/file")
def my_work_file(concert_id: str, work_id: str, request: Request, user: User = Depends(authenticated_user),
                 bands: BandRepository = Depends(get_band_repository),
                 library: LibraryRepository = Depends(get_library_repository)):
    """The whole work, to open the musician's passages and part: only of a coming concert of their bands."""
    email = invitation_email(user)
    try:
        concert, work = UUID(concert_id), UUID(work_id)
    except ValueError:
        raise HTTPException(status_code=404, detail=WORK_NOT_FOUND) from None
    source = bands.musician_work_source(email, concert, work, date.today()) if email else None
    if source is None:
        raise HTTPException(status_code=404, detail=WORK_NOT_FOUND)
    owner, fingerprint = source
    # The browser keeps the score and asks whether it changed (2026-12-29), as the director's: a band has dozens of
    # musicians. The fingerprint is the stored one, so a score the browser has is neither read nor hashed again.
    tag = '"{}"'.format(fingerprint)
    cache = {"ETag": tag, "Cache-Control": "private, no-cache"}
    if tag in [item.strip() for item in (request.headers.get("if-none-match") or "").split(",")]:
        return Response(status_code=304, headers=cache)
    found = library.work_file(owner, work)
    if found is None:
        raise HTTPException(status_code=404, detail=WORK_NOT_FOUND)
    content, file_name = found
    # The browser keeps the score and asks whether it changed (2026-12-29), as the director's: a band has dozens of musicians.
    tag = '"{}"'.format(sha256(content).hexdigest())
    cache = {"ETag": tag, "Cache-Control": "private, no-cache"}
    if tag in [item.strip() for item in (request.headers.get("if-none-match") or "").split(",")]:
        return Response(status_code=304, headers=cache)
    safe_name = "".join(character for character in file_name if character.isalnum() or character in "._- ") or "obra.musicxml"
    return Response(content=content, media_type="application/octet-stream",
                    headers={"Content-Disposition": 'attachment; filename="{}"'.format(safe_name), **cache})


class MarkIn(BaseModel):
    part: str = Field(min_length=1, max_length=200)
    measure_range: str = Field(min_length=1, max_length=40)
    status: Optional[Literal["ready", "hard"]] = None


@router.put("/me/concerts/{concert_id}/works/{work_id}/marks")
def mark_passage(concert_id: str, work_id: str, body: MarkIn, user: User = Depends(authenticated_user),
                 bands: BandRepository = Depends(get_band_repository)):
    """«Lo tengo» (ready) or «me cuesta» (hard) on a passage of the musician's part in a coming concert; None unmarks it."""
    email = invitation_email(user)
    try:
        concert, work = UUID(concert_id), UUID(work_id)
    except ValueError:
        raise HTTPException(status_code=404, detail=PASSAGE_NOT_FOUND) from None
    for item in (bands.musician_concerts(email, date.today()) if email else []):
        if item.concert_id != concert:
            continue
        for found, _, result in item.works:
            passages = musician_work(result or {}, item.instrument, item.part_number)["passages"]
            if found == work and any((passage["part"], passage["measure_range"]) == (body.part, body.measure_range)
                                     for passage in passages):
                bands.save_mark(item.musician_id, work, body.part, body.measure_range, body.status)
                return {"part": body.part, "measure_range": body.measure_range, "status": body.status}
    raise HTTPException(status_code=404, detail=PASSAGE_NOT_FOUND)


@router.get("/me/band-progress")
def band_progress(user: User = Depends(authenticated_user), bands: BandRepository = Depends(get_band_repository)):
    """How the musicians of the director's bands are doing with the passages of the coming concerts, by instrument."""
    works: dict = {}
    for mark in bands.director_marks(user.id, date.today()):
        work = works.setdefault(mark.work_id, {"work_id": str(mark.work_id), "title": mark.work, "passages": {}})
        passage = work["passages"].setdefault((mark.part, mark.measure_range), {
            "part": mark.part, "measure_range": mark.measure_range, "ready": 0, "hard": 0, "musicians": []})
        passage[mark.status] += 1
        passage["musicians"].append({"instrument": mark.instrument, "part_number": mark.part_number, "status": mark.status})
    return {"works": [{**work, "passages": list(work["passages"].values())} for work in works.values()]}
