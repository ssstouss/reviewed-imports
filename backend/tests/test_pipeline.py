from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select, text

from app.classifier import ClassificationError, KeywordClassifier, parse_model_output
from app.config import Settings
from app.db import get_engine, session_scope
from app.models import Draft, ImportJob, JobStatus
from app.pipeline import LOCK_NAMESPACE, process_job

classifier = KeywordClassifier()
URL = "https://shop.example/items/wool-coat"


def job(job_id: int) -> ImportJob:
    with session_scope() as s:
        return s.get(ImportJob, job_id)


def draft_count() -> int:
    with session_scope() as s:
        return s.scalar(select(func.count()).select_from(Draft))


def test_success_creates_one_draft(make_job, fetcher):
    job_id = make_job(URL)
    assert process_job(job_id, fetcher, classifier) == "succeeded"
    with session_scope() as s:
        d = s.scalars(select(Draft)).one()
        assert (d.category, d.attributes["material"], d.model) == ("outerwear", "wool", "keyword-v1")
    assert job(job_id).status == JobStatus.succeeded


def test_redelivery_after_success_is_a_no_op(make_job, fetcher):
    job_id = make_job(URL)
    process_job(job_id, fetcher, classifier)
    assert process_job(job_id, fetcher, classifier) == "already_done"
    assert draft_count() == 1
    assert job(job_id).attempts == 1


def test_concurrent_duplicate_backs_off_while_lock_is_held(make_job, fetcher):
    job_id = make_job(URL)
    with get_engine().connect() as other_worker:
        other_worker.execute(text("select pg_advisory_lock(:ns, :id)"), {"ns": LOCK_NAMESPACE, "id": job_id})
        assert process_job(job_id, fetcher, classifier) == "busy"
        other_worker.execute(text("select pg_advisory_unlock(:ns, :id)"), {"ns": LOCK_NAMESPACE, "id": job_id})
    assert draft_count() == 0
    assert process_job(job_id, fetcher, classifier) == "succeeded"


def test_transient_errors_retry_with_backoff_then_fail(make_job, fetcher):
    settings = Settings(max_attempts=3, retry_base_seconds=10)
    job_id = make_job("https://shop.example/items/flaky")
    assert process_job(job_id, fetcher, classifier, settings) == "retry"
    first = job(job_id)
    assert first.status == JobStatus.pending and first.attempts == 1
    assert (first.next_attempt_at - datetime.now(UTC)).total_seconds() > 5
    assert process_job(job_id, fetcher, classifier, settings) == "retry"
    assert process_job(job_id, fetcher, classifier, settings) == "failed"
    final = job(job_id)
    assert final.status == JobStatus.failed and "gave up after 3 attempts" in final.last_error
    assert draft_count() == 0


def test_permanent_error_fails_without_spending_retries(make_job, fetcher):
    job_id = make_job("https://shop.example/items/does-not-exist")
    assert process_job(job_id, fetcher, classifier) == "failed"
    assert job(job_id).attempts == 1 and job(job_id).last_error.startswith("permanent")


class BrokenModel:
    name = "broken"

    def classify(self, page):
        return parse_model_output('{"title": "x", "category": "spaceship", "confidence": 2}')


def test_invalid_model_output_never_becomes_a_draft(make_job, fetcher):
    job_id = make_job(URL)
    assert process_job(job_id, fetcher, BrokenModel()) == "retry"
    assert draft_count() == 0
    assert "model output rejected" in job(job_id).last_error


def test_parse_model_output_accepts_fenced_json():
    p = parse_model_output('```json\n{"title": "Linen shirt", "category": "Shirts", "confidence": 0.8}\n```')
    assert p.category == "shirts" and p.attributes == {}
    with pytest.raises(ClassificationError):
        parse_model_output("not json")


def test_unknown_product_gets_low_confidence_other(make_job, fetcher):
    job_id = make_job("https://shop.example/items/mystery")
    process_job(job_id, fetcher, classifier)
    with session_scope() as s:
        d = s.scalars(select(Draft)).one()
        assert d.category == "other" and d.confidence < 0.5
