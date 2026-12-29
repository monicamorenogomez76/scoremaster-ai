"""Rehearsal proposals and concert plans, calculated in turn outside the request (2026-12-29).

Each one reads its works with music21's model and walks every passage: ~13 s for a proposal and ~22 s for a concert
on Render's tenth of a CPU. Inside the request, two directors asking at once split that CPU and the rest of the app
waits with them. Here a single worker calculates one plan at a time, in the order they were asked; the request only
checks what is cheap (the works and the concert are the account's) and answers at once with the plan's place in the
queue. The browser asks for it until it is done.

The plans live in memory: none is saved until the director reviews it, so a restart only asks the browser to
propose again. A finished plan is kept a few minutes for the browser to collect it."""
import logging
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from queue import Queue
from threading import Lock, Thread
from typing import Callable, Optional
from uuid import UUID, uuid4

logger = logging.getLogger(__name__)

FAILED = "No se pudo calcular la propuesta. Vuelve a intentarlo."
KEPT = timedelta(minutes=10)
# Plans of one account waiting or being calculated: enough for a director with several tabs, not a flood.
MAX_PER_OWNER = 3


class PlanFailed(Exception):
    """A failure whose message the director can read (it names nothing internal)."""


class TooManyPlans(Exception):
    pass


@dataclass
class PlanJob:
    owner: UUID
    compute: Callable[[], dict] = field(repr=False)
    id: UUID = field(default_factory=uuid4)
    state: str = "waiting"
    result: Optional[dict] = field(default=None, repr=False)
    error: Optional[str] = None
    finished_at: Optional[datetime] = None


def _now() -> datetime:
    return datetime.now(timezone.utc)


class PlanJobs:
    def __init__(self, clock: Callable[[], datetime] = _now):
        self.clock = clock
        self.jobs: "OrderedDict[UUID, PlanJob]" = OrderedDict()
        self.lock = Lock()
        self.queue: Queue = Queue()
        self.worker: Optional[Thread] = None

    def submit(self, owner: UUID, compute: Callable[[], dict]) -> PlanJob:
        with self.lock:
            self._forget_old()
            pending = sum(1 for job in self.jobs.values() if job.owner == owner and job.state in ("waiting", "running"))
            if pending >= MAX_PER_OWNER:
                raise TooManyPlans()
            job = PlanJob(owner, compute)
            self.jobs[job.id] = job
            if self.worker is None or not self.worker.is_alive():
                self.worker = Thread(target=self._work, daemon=True, name="plan-jobs")
                self.worker.start()
        self.queue.put(job)
        return job

    def public(self, owner: UUID, job_id: UUID) -> Optional[dict]:
        """The plan as the browser sees it, or None when it is not this account's (or was forgotten)."""
        with self.lock:
            self._forget_old()
            job = self.jobs.get(job_id)
            if job is None or job.owner != owner:
                return None
            ahead = 0
            if job.state in ("waiting", "running"):
                for other in self.jobs.values():
                    if other is job:
                        break
                    if other.state in ("waiting", "running"):
                        ahead += 1
            answer = {"id": str(job.id), "state": job.state, "ahead": ahead}
            if job.state == "done":
                answer["result"] = job.result
            if job.state == "failed":
                answer["error"] = job.error
            return answer

    def wait(self) -> None:
        """Until every plan asked so far is calculated (tests)."""
        self.queue.join()

    def stop(self) -> None:
        self.wait()
        if self.worker is not None and self.worker.is_alive():
            self.queue.put(None)
            self.worker.join(5)

    def _forget_old(self) -> None:
        limit = self.clock() - KEPT
        for job_id in [job_id for job_id, job in self.jobs.items() if job.finished_at and job.finished_at < limit]:
            del self.jobs[job_id]

    def _work(self) -> None:
        while True:
            job = self.queue.get()
            try:
                if job is None:
                    return
                self._run(job)
            finally:
                self.queue.task_done()

    def _run(self, job: PlanJob) -> None:
        with self.lock:
            job.state = "running"
        try:
            result, state, error = job.compute(), "done", None
        except PlanFailed as failure:
            result, state, error = None, "failed", str(failure)
        except Exception as failure:
            # Only the name of the error: its message may carry the address of the database.
            logger.warning("No se pudo calcular una propuesta de ensayo (%s).", type(failure).__name__)
            result, state, error = None, "failed", FAILED
        with self.lock:
            job.result, job.state, job.error, job.finished_at = result, state, error, self.clock()
            job.compute = None


JOBS = PlanJobs()
