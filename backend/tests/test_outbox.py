from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.config import Settings
from app.db import get_sessionmaker, session_scope
from app.models import ImportJob, JobStatus
from app.outbox import dispatch_due


def statuses() -> dict[int, JobStatus]:
    with session_scope() as s:
        return {j.id: j.status for j in s.scalars(select(ImportJob))}


def test_dispatches_due_jobs_once(make_job):
    a = make_job("https://a.example")
    b = make_job("https://b.example", next_attempt_at=datetime.now(UTC) + timedelta(minutes=5))
    sent: list[int] = []
    assert dispatch_due(sent.append) == [a]
    assert dispatch_due(sent.append) == []
    assert sent == [a]
    assert statuses() == {a: JobStatus.dispatched, b: JobStatus.pending}


def test_broker_failure_leaves_job_pending(make_job):
    a = make_job("https://a.example")

    def broker_down(_job_id: int) -> None:
        raise ConnectionError("broker unavailable")

    with pytest.raises(ConnectionError):
        dispatch_due(broker_down)
    assert statuses()[a] == JobStatus.pending
    assert dispatch_due(lambda _: None) == [a]


def test_lost_jobs_are_dispatched_again(make_job):
    long_ago = datetime.now(UTC) - timedelta(hours=1)
    lost = make_job("https://lost.example", status=JobStatus.dispatched, dispatched_at=long_ago)
    fresh = make_job("https://fresh.example", status=JobStatus.dispatched, dispatched_at=datetime.now(UTC))
    assert dispatch_due(lambda _: None, Settings(redispatch_after_seconds=300)) == [lost]
    assert statuses()[fresh] == JobStatus.dispatched


def test_rows_locked_by_another_dispatcher_are_skipped(make_job):
    a, b = make_job("https://a.example"), make_job("https://b.example")
    other = get_sessionmaker()()
    try:
        other.scalars(select(ImportJob).where(ImportJob.id == a).with_for_update()).one()
        assert dispatch_due(lambda _: None) == [b]
    finally:
        other.rollback()
        other.close()
