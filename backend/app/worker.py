"""Celery wiring. Business logic lives in pipeline.py; this module only connects it to the broker.

acks_late: a message is acknowledged only after the task returns, so a worker that dies
mid-job leaves the message to be redelivered. That is safe because process_job is
idempotent.
"""

from __future__ import annotations

import logging
import os

from celery import Celery

from .classifier import KeywordClassifier
from .config import get_settings
from .fetcher import FixtureFetcher, HttpFetcher
from .pipeline import process_job

settings = get_settings()
celery = Celery("reviewed_imports", broker=settings.broker_url)
celery.conf.update(
    task_acks_late=True, task_reject_on_worker_lost=True, worker_prefetch_multiplier=1, task_ignore_result=True
)


def _fetcher():
    fixtures = os.getenv("RI_FIXTURES")
    return FixtureFetcher(fixtures) if fixtures else HttpFetcher()


@celery.task(name="imports.process")
def process_import(job_id: int) -> str:
    outcome = process_job(job_id, _fetcher(), KeywordClassifier())
    logging.getLogger(__name__).info("job %s -> %s", job_id, outcome)
    return outcome


def send(job_id: int) -> None:
    process_import.delay(job_id)


if __name__ == "__main__":
    # `python -m app.worker dispatch` runs the outbox dispatcher loop.
    from .outbox import run_forever

    logging.basicConfig(level=logging.INFO)
    run_forever(send)
