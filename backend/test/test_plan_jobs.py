"""Rehearsal proposals and concert plans are calculated in turn, outside the request (2026-12-29): with Render's
tenth of a CPU, two directors asking for a plan at once no longer slow down each other nor the rest of the app."""
from datetime import datetime, timedelta
from threading import Event
from uuid import uuid4

import pytest

from backend.application import plan_jobs


@pytest.fixture
def jobs():
    queue = plan_jobs.PlanJobs()
    yield queue
    queue.stop()


def test_plans_are_calculated_one_at_a_time_and_in_order(jobs):
    ana, berta = uuid4(), uuid4()
    release, order = Event(), []

    def slow():
        release.wait(5)
        order.append("first")
        return {"plan": 1}

    first = jobs.submit(ana, slow)
    second = jobs.submit(berta, lambda: order.append("second") or {"plan": 2})
    third = jobs.submit(ana, lambda: order.append("third") or {"plan": 3})

    assert jobs.public(ana, second.id) is None, "another account's plan is not found"
    waiting = jobs.public(berta, second.id)
    assert waiting["state"] in ("waiting", "running") and waiting["ahead"] == 1
    assert jobs.public(ana, third.id)["ahead"] == 2
    release.set()
    jobs.wait()

    assert order == ["first", "second", "third"]
    done = jobs.public(ana, first.id)
    assert done == {"id": str(first.id), "state": "done", "ahead": 0, "result": {"plan": 1}}


def test_a_plan_that_fails_says_so_and_the_next_one_goes_on(jobs):
    owner = uuid4()

    def broken():
        raise RuntimeError("database at postgresql://secret")

    failed = jobs.submit(owner, broken)
    after = jobs.submit(owner, lambda: {"ok": True})
    jobs.wait()

    answer = jobs.public(owner, failed.id)
    assert answer["state"] == "failed" and answer["error"] == plan_jobs.FAILED
    assert "secret" not in str(answer)
    assert jobs.public(owner, after.id)["result"] == {"ok": True}


def test_a_known_failure_keeps_its_message(jobs):
    owner = uuid4()

    def unknown_work():
        raise plan_jobs.PlanFailed("Alguna obra del ensayo no existe.")

    job = jobs.submit(owner, unknown_work)
    jobs.wait()
    assert jobs.public(owner, job.id)["error"] == "Alguna obra del ensayo no existe."


def test_finished_plans_are_forgotten_after_a_while():
    now = [datetime(2026, 12, 29, 12, 0)]
    jobs = plan_jobs.PlanJobs(clock=lambda: now[0])
    try:
        owner = uuid4()
        job = jobs.submit(owner, lambda: {"plan": 1})
        jobs.wait()
        assert jobs.public(owner, job.id)["state"] == "done"
        now[0] += plan_jobs.KEPT + timedelta(seconds=1)
        assert jobs.public(owner, job.id) is None
    finally:
        jobs.stop()


def test_an_account_cannot_queue_without_limit(jobs):
    owner, release = uuid4(), Event()
    for _ in range(plan_jobs.MAX_PER_OWNER):
        jobs.submit(owner, lambda: release.wait(5) and {})
    with pytest.raises(plan_jobs.TooManyPlans):
        jobs.submit(owner, lambda: {})
    release.set()
    jobs.wait()
