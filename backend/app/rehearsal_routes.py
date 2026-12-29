"""Saved rehearsals of the signed-in user. Every query is scoped to the owner: another user's
rehearsal answers 404, the same as one that does not exist."""
from datetime import date
from typing import Annotated, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, Field, field_validator

from backend.analyzers.difficulty import compute_difficulty_score
from backend.analyzers.rehearsal_proposal import WorkToRehearse, propose_rehearsal
from backend.application.accounts import User
from backend.application.library import LibraryRepository
from backend.app.i18n import language
from backend.application.rehearsals import (BLOCK_GROUPS, PHASES, REVIEW_STATUSES, BlockReview, Rehearsal,
                                            RehearsalBlock, RehearsalDraft, RehearsalRepository, UnknownConcert,
                                            UnknownWork)
from backend.app.dependencies import (authenticated_user, get_concert_repository, get_explanation_cache, get_explanation_provider,
                                      get_library_repository, get_rehearsal_repository, get_score_store)
from backend.application.concerts import ConcertRepository
from backend.application.rehearsal_explanation import explain_rehearsal
from backend.infrastructure.ai.demo_provider import DemoExplanationProvider
from backend.app.plan_job_routes import queued, resolved, runner
from backend.app.stored_scores import stored_score
from backend.application.plan_jobs import PlanFailed

router = APIRouter()
NOT_FOUND = "El ensayo no existe."
UNKNOWN_WORK = "Alguna obra del ensayo no existe."
UNKNOWN_CONCERT = "El concierto del ensayo no existe."

Short = Annotated[str, Field(min_length=1, max_length=80)]


def _one_of(values: tuple[str, ...], message: str):
    def check(cls, value):
        if value is not None and value not in values:
            raise ValueError(message)
        return value
    return classmethod(check)


class ReviewIn(BaseModel):
    status: str
    note: str = Field("", max_length=500)
    _known_status = field_validator("status")(_one_of(REVIEW_STATUSES, "Estado de revisión desconocido."))


class BlockIn(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    minutes: int = Field(ge=1, le=600)
    objective: str = Field("", max_length=500)
    work_id: Optional[UUID] = None
    measures: str = Field("", max_length=40)
    sections: list[Short] = Field(default_factory=list, max_length=20)
    group: str = "other"
    # Sent back when an agenda already reviewed is edited, so its review is kept.
    review: Optional[ReviewIn] = None
    parts: list[Annotated[str, Field(min_length=1, max_length=120)]] = Field(default_factory=list, max_length=80)
    _known_group = field_validator("group")(_one_of(BLOCK_GROUPS, "Tipo de bloque desconocido."))


class RehearsalIn(BaseModel):
    date: date
    time: Optional[str] = Field(None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    duration_minutes: int = Field(ge=10, le=600)
    place: Optional[str] = Field(None, max_length=200)
    objectives: str = Field("", max_length=2000)
    work_ids: list[UUID] = Field(default_factory=list, max_length=50)
    blocks: list[BlockIn] = Field(default_factory=list, max_length=50)
    concert_id: Optional[UUID] = None
    fixed: bool = False
    phase: Optional[str] = None
    _known_phase = field_validator("phase")(_one_of(PHASES, "Fase de ensayo desconocida."))

    def draft(self) -> RehearsalDraft:
        if any(block.work_id and block.work_id not in self.work_ids for block in self.blocks):
            raise HTTPException(status_code=422, detail="Cada bloque solo puede usar obras del ensayo.")
        return RehearsalDraft(self.date, self.time, self.duration_minutes, self.place or None, self.objectives,
                              tuple(dict.fromkeys(self.work_ids)),
                              tuple(RehearsalBlock(block.title, block.minutes, block.objective, block.work_id,
                                                   block.measures, tuple(block.sections), block.group,
                                                   block.review and BlockReview(block.review.status, block.review.note),
                                                   tuple(block.parts))
                                    for block in self.blocks),
                              self.concert_id, self.fixed, self.phase)


class RehearsalReviewIn(BaseModel):
    notes: str = Field("", max_length=2000)
    blocks: list[ReviewIn] = Field(default_factory=list, max_length=50)


class ProposalIn(BaseModel):
    work_ids: list[UUID] = Field(default_factory=list, max_length=12)
    duration_minutes: int = Field(ge=10, le=600)


def _rehearsal_id(value: str) -> UUID:
    try:
        return UUID(value)
    except ValueError:
        raise HTTPException(status_code=404, detail=NOT_FOUND) from None


def _public(rehearsal: Rehearsal) -> dict:
    draft, titles = rehearsal.draft, dict(rehearsal.works)
    return {"id": str(rehearsal.id), "date": draft.date.isoformat(), "time": draft.time,
            "duration_minutes": draft.duration_minutes, "place": draft.place, "objectives": draft.objectives,
            "works": [{"id": str(work), "title": title} for work, title in rehearsal.works],
            "blocks": [{"title": block.title, "minutes": block.minutes, "objective": block.objective,
                        "work_id": str(block.work_id) if block.work_id else None,
                        "work_title": titles.get(block.work_id), "measures": block.measures,
                        "sections": list(block.sections), "group": block.group,
                        "review": block.review and {"status": block.review.status, "note": block.review.note},
                        "parts": list(block.parts)}
                       for block in draft.blocks],
            "concert_id": str(draft.concert_id) if draft.concert_id else None, "fixed": draft.fixed, "phase": draft.phase,
            "reviewed_at": rehearsal.reviewed_at.isoformat() if rehearsal.reviewed_at else None,
            "review_notes": rehearsal.review_notes,
            "updated_at": rehearsal.updated_at.isoformat() if rehearsal.updated_at else None}


@router.get("/rehearsals")
def list_rehearsals(user: User = Depends(authenticated_user),
                    rehearsals: RehearsalRepository = Depends(get_rehearsal_repository)):
    return {"rehearsals": [_public(item) for item in rehearsals.list_rehearsals(user.id)]}


@router.post("/rehearsals", status_code=201)
def create_rehearsal(body: RehearsalIn, user: User = Depends(authenticated_user),
                     rehearsals: RehearsalRepository = Depends(get_rehearsal_repository)):
    try:
        return _public(rehearsals.create_rehearsal(user.id, body.draft()))
    except UnknownWork:
        raise HTTPException(status_code=422, detail=UNKNOWN_WORK) from None
    except UnknownConcert:
        raise HTTPException(status_code=422, detail=UNKNOWN_CONCERT) from None


# Declared before /rehearsals/{rehearsal_id}. Nothing is saved: the director reviews the proposal. It is calculated in turn,
# outside the request (2026-12-29): the answer is 202 and the browser asks /plan-jobs/{id} for it.
@router.post("/rehearsals/proposal", status_code=202)
def propose(body: ProposalIn, user: User = Depends(authenticated_user),
            library: LibraryRepository = Depends(get_library_repository)):
    work_ids = list(dict.fromkeys(body.work_ids))
    if any(library.get_work(user.id, work_id) is None for work_id in work_ids):
        raise HTTPException(status_code=422, detail=UNKNOWN_WORK)
    return queued(user, "rehearsal", {"work_ids": [str(work_id) for work_id in work_ids],
                                      "duration_minutes": body.duration_minutes})


@runner("rehearsal")
def proposal_of(owner: UUID, request: dict) -> dict:
    library, score_store = resolved(get_library_repository), resolved(get_score_store)
    works = []
    for work_id in request["work_ids"]:
        found = stored_score(library, owner, UUID(work_id), score_store)
        if found is None:
            raise PlanFailed(UNKNOWN_WORK)   # deleted while the proposal waited
        title, score = found
        works.append(WorkToRehearse(work_id, title, score, compute_difficulty_score(score)))
    return propose_rehearsal(works, request["duration_minutes"])


@router.get("/rehearsals/{rehearsal_id}/explanation")
def rehearsal_explanation(rehearsal_id: str, user: User = Depends(authenticated_user),
                          rehearsals: RehearsalRepository = Depends(get_rehearsal_repository),
                          library: LibraryRepository = Depends(get_library_repository),
                          concerts: ConcertRepository = Depends(get_concert_repository),
                          provider=Depends(get_explanation_provider), cache=Depends(get_explanation_cache),
                          accept_language: Optional[str] = Header(None)):
    """«¿Por qué este plan?» (step 20): from its blocks, its works' analysis, its concert and the last review, in the
    language of the interface."""
    found = rehearsals.get_rehearsal(user.id, _rehearsal_id(rehearsal_id))
    if found is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    if not found.draft.blocks:
        raise HTTPException(status_code=422, detail="El ensayo no tiene bloques que explicar.")
    analyses = {}
    for work_id, _ in found.works:
        latest = library.latest_analysis(user.id, work_id)
        if latest is not None:
            analyses[str(work_id)] = latest.result
    concert = concerts.get_concert(user.id, found.draft.concert_id) if found.draft.concert_id else None
    # The last rehearsal reviewed before this one (of the same concert, when it has one).
    earlier = [item for item in rehearsals.list_rehearsals(user.id, found.draft.concert_id)
               if item.reviewed_at and item.draft.date < found.draft.date]
    last = max(earlier, key=lambda item: (item.draft.date, item.reviewed_at), default=None)
    titles = dict(last.works) if last else {}
    pending = [{"work_id": str(block.work_id), "work_title": titles.get(block.work_id), "measures": block.measures,
                "block": block.title, "status": block.review.status}
               for block in (last.draft.blocks if last else ())
               if block.work_id and block.review and block.review.status in ("pending", "improve")]
    return explain_rehearsal(_public(found), analyses,
                             {"title": concert.draft.title, "date": concert.draft.date.isoformat()} if concert else None,
                             pending, provider, DemoExplanationProvider(), cache, language(accept_language))


# Declared before /rehearsals/{rehearsal_id}.
@router.get("/rehearsals/priorities")
def review_priorities(today: Optional[date] = None, user: User = Depends(authenticated_user),
                      rehearsals: RehearsalRepository = Depends(get_rehearsal_repository),
                      concerts: ConcertRepository = Depends(get_concert_repository)):
    """What the director left pending or to improve in the last reviewed rehearsal, block by block; nothing of a
    rehearsal for a concert already held (2026-11-22): its passages no longer need work. today is the director's."""
    today = today or date.today()
    held = {concert.id for concert in concerts.list_concerts(user.id) if concert.draft.date < today}
    reviewed = [item for item in rehearsals.list_rehearsals(user.id)
                if item.reviewed_at and item.draft.concert_id not in held]
    if not reviewed:
        return {"priorities": []}
    last = max(reviewed, key=lambda item: (item.draft.date, item.reviewed_at))
    titles = dict(last.works)
    return {"priorities": [
        {"rehearsal_id": str(last.id), "date": last.draft.date.isoformat(), "work_id": str(block.work_id),
         "title": titles.get(block.work_id), "block": block.title, "sections": list(block.sections), "parts": list(block.parts),
         "measure_range": block.measures, "status": block.review.status, "note": block.review.note, "origin": "review"}
        for block in last.draft.blocks
        if block.work_id and block.review and block.review.status in ("pending", "improve")]}


@router.get("/rehearsals/{rehearsal_id}")
def get_rehearsal(rehearsal_id: str, user: User = Depends(authenticated_user),
                  rehearsals: RehearsalRepository = Depends(get_rehearsal_repository)):
    found = rehearsals.get_rehearsal(user.id, _rehearsal_id(rehearsal_id))
    if found is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    return _public(found)


@router.put("/rehearsals/{rehearsal_id}")
def update_rehearsal(rehearsal_id: str, body: RehearsalIn, user: User = Depends(authenticated_user),
                     rehearsals: RehearsalRepository = Depends(get_rehearsal_repository)):
    try:
        updated = rehearsals.update_rehearsal(user.id, _rehearsal_id(rehearsal_id), body.draft())
    except UnknownWork:
        raise HTTPException(status_code=422, detail=UNKNOWN_WORK) from None
    except UnknownConcert:
        raise HTTPException(status_code=422, detail=UNKNOWN_CONCERT) from None
    if updated is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    return _public(updated)


@router.delete("/rehearsals/{rehearsal_id}", status_code=204)
def delete_rehearsal(rehearsal_id: str, user: User = Depends(authenticated_user),
                     rehearsals: RehearsalRepository = Depends(get_rehearsal_repository)):
    if not rehearsals.delete_rehearsal(user.id, _rehearsal_id(rehearsal_id)):
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    return Response(status_code=204)


@router.put("/rehearsals/{rehearsal_id}/review")
def review_rehearsal(rehearsal_id: str, body: RehearsalReviewIn, user: User = Depends(authenticated_user),
                     rehearsals: RehearsalRepository = Depends(get_rehearsal_repository)):
    """The director's review after the rehearsal: one status and note per block, plus general notes."""
    try:
        reviewed = rehearsals.review_rehearsal(user.id, _rehearsal_id(rehearsal_id), body.notes,
                                               tuple(BlockReview(item.status, item.note) for item in body.blocks))
    except ValueError:
        raise HTTPException(status_code=422, detail="Indica una revisión por cada bloque del ensayo.") from None
    if reviewed is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    return _public(reviewed)
