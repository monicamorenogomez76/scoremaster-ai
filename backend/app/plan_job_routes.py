"""Rehearsal proposals and concert plans calculated in turn (2026-12-29): the request that asks for one answers 202
with its place in the queue, and the browser asks here until it is done. Another account's plan answers 404."""
from typing import Callable, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import JSONResponse

from backend.app.dependencies import authenticated_user
from backend.app.i18n import language, translate
from backend.application import plan_jobs
from backend.application.accounts import User

router = APIRouter()
GONE = "La propuesta ya no está: vuelve a pedirla."
TOO_MANY = "Ya tienes varias propuestas calculándose. Espera a que terminen."


def queued(user: User, compute: Callable[[], dict]) -> JSONResponse:
    """The plan asked for, in the queue: 202 with its id, its state and how many plans go before it."""
    try:
        job = plan_jobs.JOBS.submit(user.id, compute)
    except plan_jobs.TooManyPlans:
        raise HTTPException(status_code=429, detail=TOO_MANY) from None
    return JSONResponse(plan_jobs.JOBS.public(user.id, job.id), status_code=202)


@router.get("/plan-jobs/{job_id}")
def plan_job(job_id: str, user: User = Depends(authenticated_user), accept_language: Optional[str] = Header(None)):
    try:
        found = plan_jobs.JOBS.public(user.id, UUID(job_id))
    except ValueError:
        found = None
    if found is None:
        raise HTTPException(status_code=404, detail=GONE)
    if found.get("error"):
        found["error"] = translate(found["error"], language(accept_language))
    return found
