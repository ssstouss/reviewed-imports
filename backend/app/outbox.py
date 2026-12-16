"""Transactional outbox dispatcher.

The API never talks to the broker. It commits an import_jobs row, and this loop
publishes due rows. If the API process dies after its commit, the job is still
dispatched. If this loop dies after publishing but before its own commit, the job
is published again, which the worker tolerates (see pipeline.py).

FOR UPDATE SKIP LOCKED lets several dispatchers run without handing out the same
row twice in one pass.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, or_, select

from .config import Settings, get_settings
from .db import session_scope
from .models import ImportJob, JobStatus

log = logging.getLogger(__name__)


def dispatch_due(send: Callable[[int], None], settings: Settings | None = None, limit: int = 100) -> list[int]:
    settings = settings or get_settings()
    now = datetime.now(UTC)
    stale = now - timedelta(seconds=settings.redispatch_after_seconds)
    with session_scope() as session:
        jobs = session.scalars(
            select(ImportJob)
            .where(
                or_(
                    and_(ImportJob.status == JobStatus.pending, ImportJob.next_attempt_at <= now),
                    # handed out but never finished: the worker or broker lost it
                    and_(ImportJob.status == JobStatus.dispatched, ImportJob.dispatched_at < stale),
                    and_(ImportJob.status == JobStatus.running, ImportJob.updated_at < stale),
                )
            )
            .order_by(ImportJob.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        ).all()
        for job in jobs:
            send(job.id)
            job.status = JobStatus.dispatched
            job.dispatched_at = now
        return [job.id for job in jobs]


def run_forever(send: Callable[[int], None], interval: float = 1.0) -> None:
    log.info("outbox dispatcher started")
    while True:
        try:
            sent = dispatch_due(send)
            if sent:
                log.info("dispatched %s", sent)
        except Exception:
            log.exception("dispatch pass failed; retrying")
        time.sleep(interval)
