"""Rehearsal proposals and concert plans are calculated in turn, outside the request (2026-12-29): with Render's
tenth of a CPU, two directors asking for a plan at once no longer slow down each other nor the rest of the app. The
queue is kept in the database, so a plan asked before a restart or a deploy is calculated after it."""
from datetime import datetime, timedelta, timezone
from threading import Event
from uuid import uuid4

import pytest

from backend.application import plan_jobs

NOW = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)


def queue_with(runners, repository=None, clock=lambda: NOW):
    repository = repository or plan_jobs.InMemoryPlanJobRepository()
    return plan_jobs.PlanJobs(lambda: repository, runners, clock=clock), repository


@pytest.fixture
def stopped():
    queues = []
    yield queues
    for queue in queues:
        queue.stop()


def test_plans_are_calculated_one_at_a_time_and_in_order(stopped):
    ana, berta = uuid4(), uuid4()
    release, order = Event(), []

    def run(owner, request):
        if request["n"] == 1:
            release.wait(5)
        order.append(request["n"])
        return {"plan": request["n"]}

    jobs, _ = queue_with({"rehearsal": run})
    stopped.append(jobs)
    first = jobs.submit(ana, "rehearsal", {"n": 1})
    second = jobs.submit(berta, "rehearsal", {"n": 2})
    third = jobs.submit(ana, "rehearsal", {"n": 3})

    assert jobs.public(ana, second) is None, "another account's plan is not found"
    waiting = jobs.public(berta, second)
    assert waiting["state"] == "waiting" and waiting["ahead"] == 1
    assert jobs.public(ana, third)["ahead"] == 2
    release.set()
    jobs.wait()

    assert order == [1, 2, 3]
    assert jobs.public(ana, first) == {"id": str(first), "state": "done", "ahead": 0, "result": {"plan": 1}}


def test_a_plan_that_fails_says_so_and_the_next_one_goes_on(stopped):
    owner = uuid4()

    def run(owner, request):
        if request["broken"]:
            raise RuntimeError("database at postgresql://secret")
        return {"ok": True}

    jobs, _ = queue_with({"rehearsal": run})
    stopped.append(jobs)
    failed = jobs.submit(owner, "rehearsal", {"broken": True})
    after = jobs.submit(owner, "rehearsal", {"broken": False})
    jobs.wait()

    answer = jobs.public(owner, failed)
    assert answer["state"] == "failed" and answer["error"] == plan_jobs.FAILED
    assert "secret" not in str(answer)
    assert jobs.public(owner, after)["result"] == {"ok": True}


def test_a_known_failure_keeps_its_message(stopped):
    owner = uuid4()

    def run(owner, request):
        raise plan_jobs.PlanFailed("Alguna obra del ensayo no existe.")

    jobs, _ = queue_with({"rehearsal": run})
    stopped.append(jobs)
    job = jobs.submit(owner, "rehearsal", {})
    jobs.wait()
    assert jobs.public(owner, job)["error"] == "Alguna obra del ensayo no existe."


def test_finished_plans_are_forgotten_after_a_while(stopped):
    now = [NOW]
    jobs, _ = queue_with({"rehearsal": lambda owner, request: {"plan": 1}}, clock=lambda: now[0])
    stopped.append(jobs)
    owner = uuid4()
    job = jobs.submit(owner, "rehearsal", {})
    jobs.wait()
    assert jobs.public(owner, job)["state"] == "done"
    now[0] += plan_jobs.KEPT + timedelta(seconds=1)
    assert jobs.public(owner, job) is None


def test_an_account_cannot_queue_without_limit(stopped):
    owner, release = uuid4(), Event()
    jobs, _ = queue_with({"rehearsal": lambda owner, request: release.wait(5) and {}})
    stopped.append(jobs)
    for _ in range(plan_jobs.MAX_PER_OWNER):
        jobs.submit(owner, "rehearsal", {})
    with pytest.raises(plan_jobs.TooManyPlans):
        jobs.submit(owner, "rehearsal", {})
    release.set()
    jobs.wait()


def test_a_plan_asked_before_a_restart_is_calculated_after_it(stopped):
    """The queue is in the database: the new process finds what the old one left waiting or half done."""
    owner = uuid4()
    repository = plan_jobs.InMemoryPlanJobRepository()
    waiting = repository.add(owner, "concert", {"concert_id": "c1"}, NOW)
    cut_short = repository.add(owner, "concert", {"concert_id": "c2"}, NOW)
    assert repository.claim_next(NOW, NOW).id == waiting          # the old process was calculating it...
    repository.claim_next(NOW, NOW)                               # ...and this one too, when it stopped
    later = NOW + plan_jobs.STALE + timedelta(seconds=1)

    jobs, _ = queue_with({"concert": lambda owner, request: {"concert": request["concert_id"]}}, repository,
                         clock=lambda: later)
    stopped.append(jobs)
    jobs.start()
    jobs.wait()

    assert jobs.public(owner, waiting)["result"] == {"concert": "c1"}
    assert jobs.public(owner, cut_short)["result"] == {"concert": "c2"}


def test_a_plan_that_keeps_stopping_the_server_is_given_up(stopped):
    """Out of memory, the process dies with the plan: after two tries it fails instead of taking the server down again."""
    owner = uuid4()
    repository = plan_jobs.InMemoryPlanJobRepository()
    job = repository.add(owner, "concert", {}, NOW)
    moment = NOW
    for _ in range(plan_jobs.MAX_ATTEMPTS):
        assert repository.claim_next(moment, moment - plan_jobs.STALE).id == job
        moment += plan_jobs.STALE + timedelta(seconds=1)
    jobs, _ = queue_with({"concert": lambda owner, request: pytest.fail("tried again")}, repository, clock=lambda: moment)
    stopped.append(jobs)
    jobs.start()
    jobs.wait()
    assert jobs.public(owner, job)["state"] == "failed" and jobs.public(owner, job)["error"] == plan_jobs.FAILED
