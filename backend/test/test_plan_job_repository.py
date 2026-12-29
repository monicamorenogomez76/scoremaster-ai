"""The queue of plans in PostgreSQL (2026-12-29): the same behaviour as the in-memory one, kept across restarts."""
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import text

from backend.application import plan_jobs
from backend.infrastructure.plan_job_repository import PostgresPlanJobRepository
from backend.test.test_plan_jobs import NOW


@pytest.fixture
def repository(postgres_engine):
    owners = [uuid4(), uuid4()]
    with postgres_engine.begin() as connection:
        for owner in owners:
            connection.execute(text("INSERT INTO users (id, email, display_name, password_hash) VALUES (:id, :email, 'x', 'x')"),
                               {"id": owner, "email": str(owner) + "@banda.test"})
    return PostgresPlanJobRepository(postgres_engine), owners


def test_plans_wait_in_order_and_only_their_owner_sees_them(repository):
    queue, (ana, berta) = repository
    first = queue.add(ana, "rehearsal", {"work_ids": ["w1"], "duration_minutes": 60}, NOW)
    second = queue.add(berta, "concert", {"concert_id": "c1", "today": "2026-12-29"}, NOW)

    assert queue.find(berta, first) is None
    assert queue.find(berta, second) == {"id": str(second), "state": "waiting", "ahead": 1}
    assert queue.pending_of(ana) == 1 and queue.busy() == 2

    claimed = queue.claim_next(NOW, NOW - plan_jobs.STALE)
    assert (claimed.id, claimed.owner, claimed.kind, claimed.request) == (first, ana, "rehearsal", {"work_ids": ["w1"], "duration_minutes": 60})
    assert queue.find(ana, first)["state"] == "running"
    queue.finish(first, {"blocks": []}, None, NOW)
    assert queue.find(ana, first) == {"id": str(first), "state": "done", "ahead": 0, "result": {"blocks": []}}
    assert queue.find(berta, second)["ahead"] == 0

    queue.forget_finished(NOW + timedelta(seconds=1))
    assert queue.find(ana, first) is None and queue.find(berta, second) is not None


def test_a_plan_cut_short_goes_back_to_the_queue_and_is_given_up_after_two_tries(repository):
    queue, (ana, _) = repository
    job = queue.add(ana, "concert", {}, NOW)
    moment = NOW
    for _ in range(plan_jobs.MAX_ATTEMPTS):
        assert queue.claim_next(moment, moment - plan_jobs.STALE).id == job
        moment += plan_jobs.STALE + timedelta(seconds=1)
    assert queue.claim_next(moment, moment - plan_jobs.STALE) is None
    assert queue.find(ana, job) == {"id": str(job), "state": "failed", "ahead": 0, "error": plan_jobs.FAILED}


def test_two_servers_never_take_the_same_plan(repository, postgres_engine):
    queue, (ana, _) = repository
    first, second = queue.add(ana, "rehearsal", {}, NOW), queue.add(ana, "rehearsal", {}, NOW)
    with postgres_engine.connect() as other:
        with other.begin():
            other.execute(text("SELECT id FROM plan_jobs WHERE id = :id FOR UPDATE"), {"id": first})
            assert queue.claim_next(NOW, NOW - plan_jobs.STALE).id == second


def test_deleting_an_account_deletes_its_plans(repository, postgres_engine):
    queue, (ana, _) = repository
    job = queue.add(ana, "rehearsal", {}, NOW)
    with postgres_engine.begin() as connection:
        connection.execute(text("DELETE FROM users WHERE id = :id"), {"id": ana})
    assert queue.find(ana, job) is None
