import os
import secrets
from functools import lru_cache
from typing import Optional

from fastapi import Depends, HTTPException, Request

from backend.application.accounts import AccountRepository, User
from backend.application.analysis_repository import AnalysisRepository
from backend.application.bands import BandRepository
from backend.application.concerts import ConcertRepository
from backend.application.evaluations import EvaluationRepository
from backend.application.instruments import InstrumentRepository
from backend.application.library import LibraryRepository
from backend.application.mail import Mailer
from backend.application.pdf_imports import OmrDispatcher, PdfImportRepository
from backend.application.rehearsals import RehearsalRepository
from backend.application.auth import AuthService
from backend.infrastructure.account_repository import PostgresAccountRepository
from backend.infrastructure.analysis_repository import PostgresAnalysisRepository
from backend.infrastructure.band_repository import PostgresBandRepository
from backend.infrastructure.concert_repository import PostgresConcertRepository
from backend.infrastructure.evaluation_repository import PostgresEvaluationRepository
from backend.infrastructure.instrument_repository import PostgresInstrumentRepository
from backend.infrastructure.library_repository import PostgresLibraryRepository
from backend.infrastructure.mailer import mailer_from_env
from backend.infrastructure.ai_usage_repository import PostgresAiUsageRepository
from backend.infrastructure.omr_dispatcher import configured_dispatcher
from backend.infrastructure.pdf_import_repository import PostgresPdfImportRepository
from backend.infrastructure.plan_job_repository import PostgresPlanJobRepository
from backend.application.plan_jobs import InMemoryPlanJobRepository, PlanJobRepository
from backend.infrastructure.ai.demo_provider import DemoExplanationProvider
from backend.infrastructure.ai.gemini_provider import shared_provider, shared_analysis_provider, shared_review_provider
from backend.infrastructure.explanation_cache import PostgresExplanationCache
from backend.infrastructure.prepared_store import PostgresPreparedStore
from backend.infrastructure.personal_data import PostgresPersonalData
from backend.infrastructure.rehearsal_repository import PostgresRehearsalRepository
from backend.infrastructure.database import database_engine


STORAGE_UNAVAILABLE = 'No se pudo guardar el análisis. Comprueba PostgreSQL y vuelve a intentarlo.'
ACCOUNTS_UNAVAILABLE = 'No se pudo acceder a las cuentas. Comprueba PostgreSQL y vuelve a intentarlo.'
SESSION_COOKIE = 'scoremaster_session'
CSRF_HEADER = 'X-CSRF-Token'
SAFE_METHODS = {'GET', 'HEAD', 'OPTIONS'}


@lru_cache(maxsize=1)
def analysis_engine():
    return database_engine()


def get_analysis_repository() -> AnalysisRepository:
    try:
        return PostgresAnalysisRepository(analysis_engine())
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=STORAGE_UNAVAILABLE) from exc


def get_ai_usage_repository() -> PostgresAiUsageRepository:
    try:
        return PostgresAiUsageRepository(analysis_engine())
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=STORAGE_UNAVAILABLE) from exc


def get_mailer() -> Optional[Mailer]:
    """None when password recovery is off (production without a mail service)."""
    return mailer_from_env()


def get_account_repository() -> AccountRepository:
    try:
        return PostgresAccountRepository(analysis_engine())
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=ACCOUNTS_UNAVAILABLE) from exc


def get_personal_data() -> PostgresPersonalData:
    try:
        return PostgresPersonalData(analysis_engine())
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=ACCOUNTS_UNAVAILABLE) from exc


def get_library_repository() -> LibraryRepository:
    try:
        return PostgresLibraryRepository(analysis_engine())
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=STORAGE_UNAVAILABLE) from exc


def get_playback_store() -> Optional[PostgresPreparedStore]:
    """Works prepared for playback; without a database they are kept only in memory."""
    try:
        return PostgresPreparedStore(analysis_engine(), 'playback')
    except ValueError:
        return None


def get_score_store() -> Optional[PostgresPreparedStore]:
    """Parsed musical models of the works; without a database they are kept only in memory."""
    try:
        return PostgresPreparedStore(analysis_engine(), 'score')
    except ValueError:
        return None


def get_explanation_provider():
    """Gemini when GEMINI_API_KEY is set (step 21); otherwise the demo, always identified as such."""
    return shared_provider() or DemoExplanationProvider()


def get_review_provider():
    """The provider of the independent review (method B): GEMINI_REVIEW_MODEL or the same as the explanations.
    Without a key it is the demo, which cannot review: the campaign answers 409."""
    return shared_review_provider() or DemoExplanationProvider()


def get_analysis_provider():
    """The provider of the commentary of the musical analysis: GEMINI_ANALYSIS_MODEL or the capable model (2026-11-20)."""
    return shared_analysis_provider() or DemoExplanationProvider()


def get_explanation_cache() -> Optional[PostgresExplanationCache]:
    """Valid AI explanations kept for reuse (step 23); without a database nothing is kept."""
    try:
        return PostgresExplanationCache(analysis_engine())
    except ValueError:
        return None


def get_rehearsal_repository() -> RehearsalRepository:
    try:
        return PostgresRehearsalRepository(analysis_engine())
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=STORAGE_UNAVAILABLE) from exc


def get_band_repository() -> BandRepository:
    try:
        return PostgresBandRepository(analysis_engine())
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=STORAGE_UNAVAILABLE) from exc


def get_evaluation_repository() -> EvaluationRepository:
    try:
        return PostgresEvaluationRepository(analysis_engine())
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=STORAGE_UNAVAILABLE) from exc


def get_concert_repository() -> ConcertRepository:
    try:
        return PostgresConcertRepository(analysis_engine())
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=STORAGE_UNAVAILABLE) from exc


_plans_in_memory = InMemoryPlanJobRepository()


def get_plan_job_repository() -> PlanJobRepository:
    """The queue of rehearsal proposals and concert plans (2026-12-29); without a database it lives in memory."""
    try:
        return PostgresPlanJobRepository(analysis_engine())
    except ValueError:
        return _plans_in_memory


def get_pdf_import_repository() -> PdfImportRepository:
    try:
        return PostgresPdfImportRepository(analysis_engine())
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=STORAGE_UNAVAILABLE) from exc


def get_instrument_repository() -> InstrumentRepository:
    try:
        return PostgresInstrumentRepository(analysis_engine())
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=STORAGE_UNAVAILABLE) from exc


def get_instrument_store() -> Optional[InstrumentRepository]:
    """Names learnt and instruments created by each account; without a database nothing is learnt."""
    try:
        return PostgresInstrumentRepository(analysis_engine())
    except ValueError:
        return None


def get_omr_dispatcher() -> Optional[OmrDispatcher]:
    """The PDF reader in GitHub Actions, when OMR_GITHUB_REPO and OMR_GITHUB_TOKEN are set (2026-10-27)."""
    return configured_dispatcher()


def authenticated_user(request: Request, accounts: AccountRepository = Depends(get_account_repository)) -> User:
    """The signed-in user; state-changing requests must also echo the session's CSRF token."""
    current = AuthService(accounts).current(request.cookies.get(SESSION_COOKIE, ''))
    if current is None:
        raise HTTPException(status_code=401, detail='Inicia sesión para continuar.')
    user, session = current
    if request.method not in SAFE_METHODS and not secrets.compare_digest(
            request.headers.get(CSRF_HEADER, ''), session.csrf_token):
        raise HTTPException(status_code=403, detail='La petición no es válida. Recarga la página.')
    return user


def is_admin(user: User) -> bool:
    """Administrators (ADMIN_EMAILS, separated by commas) manage the evaluation campaigns: only they see the
    musicians' emails and results; any other account only rates what it is invited to (decided
    2026-10-14). Read on every request, so changing the variable needs no restart of the code."""
    admins = {item.strip().lower() for item in os.environ.get("ADMIN_EMAILS", "").split(",") if item.strip()}
    return user.email.strip().lower() in admins and _email_confirmed(user)


def _email_confirmed(user: User) -> bool:
    """In production the email decides only once confirmed (2026-10-30): registration did not prove it, and anyone
    could register the administration's email first. Locally and in CI it is not asked."""
    return user.email_verified or os.environ.get("APP_ENV") != "production"


def invitation_email(user: User) -> Optional[str]:
    """The email an account is invited by to rate campaigns: none until it is confirmed (in production)."""
    return user.email if _email_confirmed(user) else None


def close_analysis_engine():
    if analysis_engine.cache_info().currsize:
        analysis_engine().dispose()
        analysis_engine.cache_clear()
