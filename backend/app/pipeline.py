"""Processing one import job.

Delivery from the broker is at-least-once, so this function must be safe to run twice
for the same job, including twice at the same moment:

1. A session-level PostgreSQL advisory lock keyed on the job id. A concurrent
   duplicate fails to take it and exits.
2. A terminal-state check after taking the lock. A late duplicate sees "succeeded"
   and exits.
3. A unique constraint on drafts.job_id as the last line of defence.

The network calls (fetch, classify) happen between two short transactions, so no
database transaction stays open while waiting on a remote service. Retries are not
scheduled in the broker: the job goes back to "pending" with a later next_attempt_at,
and the outbox dispatcher picks it up. There is one retry path, and it is durable.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session

from .classifier import ClassificationError, Classifier
from .config import Settings, get_settings
from .db import get_engine
from .fetcher import Fetcher, PermanentFetchError, TransientFetchError
from .models import Draft, ImportJob, JobStatus

log = logging.getLogger(__name__)
LOCK_NAMESPACE = 7311  # first key of pg_advisory_lock(int, int); the job id is the second


def backoff(attempt: int, settings: Settings) -> timedelta:
    return timedelta(seconds=settings.retry_base_seconds * 2 ** (attempt - 1))


def process_job(job_id: int, fetcher: Fetcher, classifier: Classifier, settings: Settings | None = None) -> str:
    settings = settings or get_settings()
    with get_engine().connect() as conn:
        locked = conn.execute(
            text("select pg_try_advisory_lock(:ns, :id)"), {"ns": LOCK_NAMESPACE, "id": job_id}
        ).scalar()
        conn.commit()
        if not locked:
            log.info("job %s is being processed elsewhere; skipping duplicate delivery", job_id)
            return "busy"
        try:
            with Session(bind=conn, expire_on_commit=False) as session:
                return _run(session, job_id, fetcher, classifier, settings)
        finally:
            conn.rollback()
            conn.execute(text("select pg_advisory_unlock(:ns, :id)"), {"ns": LOCK_NAMESPACE, "id": job_id})
            conn.commit()


def _run(session: Session, job_id: int, fetcher: Fetcher, classifier: Classifier, settings: Settings) -> str:
    job = session.get(ImportJob, job_id)
    if job is None:
        return "missing"
    if job.status.terminal:
        return "already_done"
    job.status = JobStatus.running
    job.attempts += 1
    session.commit()

    try:
        page = fetcher.fetch(job.source_url)
        proposal = classifier.classify(page)
    except PermanentFetchError as error:
        return _fail(session, job, f"permanent: {error}")
    except (TransientFetchError, ClassificationError) as error:
        return _retry_or_fail(session, job, str(error), settings)
    except Exception as error:  # unknown failures get the bounded retry budget too
        log.exception("job %s: unexpected error", job_id)
        return _retry_or_fail(session, job, f"{type(error).__name__}: {error}", settings)

    session.add(
        Draft(
            job_id=job.id,
            title=proposal.title,
            category=proposal.category,
            attributes=proposal.attributes,
            confidence=proposal.confidence,
            model=classifier.name,
        )
    )
    job.status = JobStatus.succeeded
    job.last_error = None
    session.commit()
    return "succeeded"


def _fail(session: Session, job: ImportJob, reason: str) -> str:
    job.status = JobStatus.failed
    job.last_error = reason[:2000]
    session.commit()
    return "failed"


def _retry_or_fail(session: Session, job: ImportJob, reason: str, settings: Settings) -> str:
    if job.attempts >= settings.max_attempts:
        return _fail(session, job, f"gave up after {job.attempts} attempts: {reason}")
    job.status = JobStatus.pending
    job.last_error = reason[:2000]
    job.dispatched_at = None
    job.next_attempt_at = datetime.now(UTC) + backoff(job.attempts, settings)
    session.commit()
    return "retry"
