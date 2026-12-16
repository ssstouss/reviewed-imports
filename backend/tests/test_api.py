from sqlalchemy import func, select

from app.classifier import KeywordClassifier
from app.db import session_scope
from app.models import ImportJob, JobStatus, Product
from app.pipeline import process_job

REVIEWER = {"X-Reviewer": "anna"}
COAT = "https://shop.example/items/wool-coat"
SHIRT = "https://shop.example/items/linen-shirt"


def drafts_for(client, fetcher, *urls):
    jobs = client.post("/imports", json={"urls": list(urls)}).json()["jobs"]
    for j in jobs:
        process_job(j["id"], fetcher, KeywordClassifier())
    return client.get("/drafts").json()


def product_count() -> int:
    with session_scope() as s:
        return s.scalar(select(func.count()).select_from(Product))


def test_submitting_the_same_url_twice_creates_one_job(client):
    first = client.post("/imports", json={"urls": [COAT, COAT, SHIRT]})
    assert first.status_code == 202 and first.json()["created"] == 2
    again = client.post("/imports", json={"urls": [COAT]}).json()
    assert again["created"] == 0 and again["jobs"][0]["id"] == first.json()["jobs"][0]["id"]


def test_import_budget_is_enforced(client):
    for _ in range(5):
        assert client.post("/imports", json={"urls": [COAT]}).status_code == 202
    blocked = client.post("/imports", json={"urls": [COAT]})
    assert blocked.status_code == 429 and int(blocked.headers["Retry-After"]) > 0


def test_failed_job_can_be_resubmitted(client):
    job_id = client.post("/imports", json={"urls": [COAT]}).json()["jobs"][0]["id"]
    with session_scope() as s:
        job = s.get(ImportJob, job_id)
        job.status, job.attempts = JobStatus.failed, 3
    job = client.post("/imports", json={"urls": [COAT]}).json()["jobs"][0]
    assert (job["status"], job["attempts"]) == ("pending", 0)


def test_edit_requires_current_version(client, fetcher):
    draft = drafts_for(client, fetcher, COAT)[0]
    edited = client.patch(
        f"/drafts/{draft['id']}", headers=REVIEWER, json={"version": draft["version"], "title": "Camel wool coat"}
    )
    assert edited.status_code == 200 and edited.json()["version"] == draft["version"] + 1
    stale = client.patch(
        f"/drafts/{draft['id']}", headers=REVIEWER, json={"version": draft["version"], "category": "knitwear"}
    )
    assert stale.status_code == 409
    assert stale.json()["detail"]["current"]["title"] == "Camel wool coat"


def test_approve_publishes_exactly_once(client, fetcher):
    draft = drafts_for(client, fetcher, COAT)[0]
    ok = client.post(f"/drafts/{draft['id']}/approve", headers=REVIEWER, json={"version": draft["version"]})
    assert ok.status_code == 200 and ok.json()["status"] == "approved"
    again = client.post(f"/drafts/{draft['id']}/approve", headers=REVIEWER, json={"version": ok.json()["version"]})
    assert again.status_code == 409
    assert product_count() == 1
    assert client.get("/products").json()[0]["published_by"] == "anna"


def test_reviewer_is_required(client, fetcher):
    draft = drafts_for(client, fetcher, COAT)[0]
    assert client.post(f"/drafts/{draft['id']}/approve", json={"version": 1}).status_code == 422


def test_bulk_approve_skips_stale_items(client, fetcher):
    coat, shirt = sorted(drafts_for(client, fetcher, COAT, SHIRT), key=lambda d: d["id"])
    client.patch(f"/drafts/{shirt['id']}", headers=REVIEWER, json={"version": shirt["version"], "title": "Shirt"})
    result = client.post(
        "/drafts/bulk-approve",
        headers=REVIEWER,
        json={
            "items": [
                {"id": coat["id"], "version": coat["version"]},
                {"id": shirt["id"], "version": shirt["version"]},
                {"id": 999, "version": 1},
            ]
        },
    ).json()
    assert result == {"approved": [coat["id"]], "conflicts": [shirt["id"], 999]}
    assert product_count() == 1


def test_low_confidence_drafts_are_flagged_and_listed_first(client, fetcher):
    drafts = drafts_for(client, fetcher, COAT, "https://shop.example/items/mystery")
    assert drafts[0]["low_confidence"] is True and drafts[0]["category"] == "other"
    assert drafts[1]["low_confidence"] is False
