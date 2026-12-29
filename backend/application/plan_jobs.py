"""Rehearsal proposals and concert plans, calculated in turn outside the request (2026-12-29).

Each one reads its works with music21's model and walks every passage: ~13 s for a proposal and ~22 s for a concert
on Render's tenth of a CPU. Inside the request, two directors asking at once split that CPU and the rest of the app
waited with them. Here a single worker calculates one plan at a time, in the order they were asked; the request only
checks what is cheap (the works and the concert are the account's) and answers at once with the plan's place in the
queue. The browser asks for it until it is done.

The queue is kept in the database (table plan_jobs, migration 0033): a plan asked before a restart or a deploy is
calculated after it, and one cut short by a restart starts again. The worker only asks the database when a plan is
asked or the server starts, never while the queue is empty, so it does not keep the database awake. A finished plan is
kept a few minutes for the browser to collect it, then forgotten: none is saved until the director reviews it."""
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from itertools import count
from threading import Event, Lock, Thread
from time import monotonic, sleep
from typing import Callable, Optional, Protocol
from uuid import UUID, uuid4

logger = logging.getLogger(__name__)

FAILED = "No se pudo calcular la propuesta. Vuelve a intentarlo."
KEPT = timedelta(minutes=10)
# A plan still "running" this long after it started was cut short by a restart: it goes back to the queue.
STALE = timedelta(minutes=3)
# A plan that was cut short this many times is given up: out of memory, it would take the server down again.
MAX_ATTEMPTS = 2
# Plans of one account waiting or being calculated: enough for a director with several tabs, not a flood.
MAX_PER_OWNER = 3
PENDING = ("waiting", "running")


class PlanFailed(Exception):
    """A failure whose message the director can read (it names nothing internal)."""


class TooManyPlans(Exception):
    pass


@dataclass(frozen=True)
class ClaimedPlan:
    id: UUID
    owner: UUID
    kind: str
    request: dict


class PlanJobRepository(Protocol):
    def add(self, owner: UUID, kind: str, request: dict, now: datetime) -> UUID: ...

    def pending_of(self, owner: UUID) -> int: ...

    def find(self, owner: UUID, job_id: UUID) -> Optional[dict]:
        """{id, state, ahead} plus result (done) or error (failed); None when it is not the owner's."""

    def claim_next(self, now: datetime, stale_before: datetime) -> Optional[ClaimedPlan]:
        """Gives back to the queue the plans cut short (started before stale_before), failing those tried
        MAX_ATTEMPTS times, then takes the oldest waiting one."""

    def finish(self, job_id: UUID, result: Optional[dict], error: Optional[str], now: datetime) -> None: ...

    def forget_finished(self, before: datetime) -> None: ...

    def busy(self) -> int:
        """Plans waiting or being calculated, of every account."""


@dataclass
class _Row:
    id: UUID
    owner: UUID
    kind: str
    request: dict
    seq: int
    state: str = "waiting"
    result: Optional[dict] = None
    error: Optional[str] = None
    attempts: int = 0
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None


@dataclass
class InMemoryPlanJobRepository:
    """The same queue without a database (tests, and the app without DATABASE_URL)."""
    rows: dict = field(default_factory=dict)
    lock: Lock = field(default_factory=Lock)
    sequence: count = field(default_factory=count)

    def add(self, owner, kind, request, now):
        with self.lock:
            row = _Row(uuid4(), owner, kind, dict(request), next(self.sequence))
            self.rows[row.id] = row
            return row.id

    def pending_of(self, owner):
        with self.lock:
            return sum(1 for row in self.rows.values() if row.owner == owner and row.state in PENDING)

    def find(self, owner, job_id):
        with self.lock:
            row = self.rows.get(job_id)
            if row is None or row.owner != owner:
                return None
            ahead = sum(1 for other in self.rows.values() if other.state in PENDING and other.seq < row.seq) \
                if row.state in PENDING else 0
            return public(row.id, row.state, ahead, row.result, row.error)

    def claim_next(self, now, stale_before):
        with self.lock:
            for row in self.rows.values():
                if row.state == "running" and row.started_at < stale_before:
                    if row.attempts >= MAX_ATTEMPTS:
                        row.state, row.error, row.finished_at = "failed", FAILED, now
                    else:
                        row.state = "waiting"
            waiting = [row for row in self.rows.values() if row.state == "waiting"]
            if not waiting:
                return None
            row = min(waiting, key=lambda item: item.seq)
            row.state, row.started_at, row.attempts = "running", now, row.attempts + 1
            return ClaimedPlan(row.id, row.owner, row.kind, dict(row.request))

    def finish(self, job_id, result, error, now):
        with self.lock:
            row = self.rows[job_id]
            row.state, row.result, row.error, row.finished_at = ("failed" if error else "done"), result, error, now

    def forget_finished(self, before):
        with self.lock:
            for job_id in [key for key, row in self.rows.items() if row.finished_at and row.finished_at < before]:
                del self.rows[job_id]

    def busy(self):
        with self.lock:
            return sum(1 for row in self.rows.values() if row.state in PENDING)


def public(job_id: UUID, state: str, ahead: int, result: Optional[dict], error: Optional[str]) -> dict:
    answer = {"id": str(job_id), "state": state, "ahead": ahead}
    if state == "done":
        answer["result"] = result
    if state == "failed":
        answer["error"] = error
    return answer


def _now() -> datetime:
    return datetime.now(timezone.utc)


Runner = Callable[[UUID, dict], dict]


class PlanJobs:
    """The single worker. repository is called each time, so it follows the configured database."""

    def __init__(self, repository: Callable[[], PlanJobRepository], runners: dict, clock: Callable[[], datetime] = _now):
        self.repository, self.runners, self.clock = repository, runners, clock
        self.wake, self.lock, self.idle = Event(), Lock(), Event()
        self.idle.set()
        self.worker: Optional[Thread] = None
        self.stopping = False

    def submit(self, owner: UUID, kind: str, request: dict) -> UUID:
        repository = self.repository()
        repository.forget_finished(self.clock() - KEPT)
        if repository.pending_of(owner) >= MAX_PER_OWNER:
            raise TooManyPlans()
        job_id = repository.add(owner, kind, request, self.clock())
        self.start()
        return job_id

    def public(self, owner: UUID, job_id: UUID) -> Optional[dict]:
        repository = self.repository()
        repository.forget_finished(self.clock() - KEPT)
        return repository.find(owner, job_id)

    def start(self) -> None:
        """Starts the worker if it is not running, and wakes it: it calculates every plan waiting, then sleeps."""
        with self.lock:
            self.stopping = False
            self.idle.clear()
            if self.worker is None or not self.worker.is_alive():
                self.worker = Thread(target=self._work, daemon=True, name="plan-jobs")
                self.worker.start()
        self.wake.set()

    def wait(self, timeout: float = 60) -> None:
        """Until every plan asked so far is calculated (tests and the demo's seed)."""
        until = monotonic() + timeout
        while monotonic() < until:
            if self.idle.is_set() and not self.wake.is_set():
                return
            sleep(0.01)

    def stop(self) -> None:
        self.wait()
        with self.lock:
            self.stopping = True
        self.wake.set()
        if self.worker is not None:
            self.worker.join(5)

    def _work(self) -> None:
        while True:
            self.wake.wait()
            self.wake.clear()
            if self.stopping:
                self.idle.set()
                return
            try:
                while self._run_next():
                    pass
            except Exception as failure:
                # Without the database (a restart, Neon waking up) the plans wait for the next one asked.
                logger.warning("No se pudo leer la cola de propuestas de ensayo (%s).", type(failure).__name__)
            if not self.wake.is_set():
                self.idle.set()

    def _run_next(self) -> bool:
        repository, now = self.repository(), self.clock()
        claimed = repository.claim_next(now, now - STALE)
        if claimed is None:
            return False
        try:
            result, error = self.runners[claimed.kind](claimed.owner, claimed.request), None
        except PlanFailed as failure:
            result, error = None, str(failure)
        except Exception as failure:
            # Only the name of the error: its message may carry the address of the database.
            logger.warning("No se pudo calcular una propuesta de ensayo (%s).", type(failure).__name__)
            result, error = None, FAILED
        repository.finish(claimed.id, result, error, self.clock())
        return True
