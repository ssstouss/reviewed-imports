"""HTTP API for submitting imports and reviewing drafts.

Authentication is out of scope for this demo: mutating review calls require an
X-Reviewer header as a stand-in for the authenticated user.
"""

from __future__ import annotations

import hashlib
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from redis import Redis
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, joinedload

from .config import get_settings
from .db import get_session
from .models import Draft, DraftStatus, ImportJob, JobStatus, Product
from .ratelimit import ImportBudget
from .schemas import BulkApprove, BulkResult, Decision, DraftEdit, DraftOut, ImportRequest, ImportResponse, JobOut

app = FastAPI(title="reviewed-imports", version="0.1.0")
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173"], allow_methods=["*"], allow_headers=["*"])

SessionDep = Annotated[Session, Depends(get_session)]
Reviewer = Annotated[str, Header(alias="X-Reviewer", min_length=1, max_length=64)]


def get_budget(request: Request) -> ImportBudget:
    budget = getattr(request.app.state, "budget", None)
    if budget is None:
        settings = get_settings()
        budget = ImportBudget(Redis.from_url(settings.redis_url), settings.import_limit, settings.import_window_seconds)
        request.app.state.budget = budget
    return budget


def idempotency_key(url: str) -> str:
    return hashlib.sha256(url.strip().encode()).hexdigest()


def to_out(draft: Draft) -> DraftOut:
    return DraftOut(
        id=draft.id,
        job_id=draft.job_id,
        source_url=draft.job.source_url,
        title=draft.title,
        category=draft.category,
        attributes=draft.attributes,
        confidence=draft.confidence,
        model=draft.model,
        status=draft.status,
        version=draft.version,
        reviewed_by=draft.reviewed_by,
        low_confidence=draft.confidence < get_settings().low_confidence,
    )


def conflict(draft: Draft, message: str) -> HTTPException:
    # The current state goes back to the client so the UI can show what changed.
    return HTTPException(409, {"message": message, "current": to_out(draft).model_dump(mode="json")})


def load_for_update(session: Session, draft_id: int) -> Draft:
    draft = session.scalars(
        select(Draft).options(joinedload(Draft.job)).where(Draft.id == draft_id).with_for_update(of=Draft)
    ).first()
    if draft is None:
        raise HTTPException(404, "draft not found")
    return draft


def check(draft: Draft, version: int) -> None:
    if draft.version != version:
        raise conflict(draft, "This draft was changed by someone else.")
    if draft.status != DraftStatus.pending_review:
        raise conflict(draft, f"This draft is already {draft.status.value}.")


@app.get("/health")
def health() -> dict:
    return {"ok": True}


@app.post("/imports", status_code=202, response_model=ImportResponse)
def create_imports(
    body: ImportRequest,
    request: Request,
    response: Response,
    session: SessionDep,
    budget: Annotated[ImportBudget, Depends(get_budget)],
) -> ImportResponse:
    decision = budget.take(request.client.host if request.client else "unknown")
    if not decision.allowed:
        raise HTTPException(429, "import budget exhausted", headers={"Retry-After": str(decision.retry_after)})
    response.headers["X-Import-Budget-Remaining"] = str(decision.remaining)

    urls = list(dict.fromkeys(str(u) for u in body.urls))
    rows = [{"idempotency_key": idempotency_key(u), "source_url": u} for u in urls]
    # Concurrent submissions of the same URL cannot both insert.
    inserted = session.scalars(
        insert(ImportJob)
        .values(rows)
        .on_conflict_do_nothing(index_elements=["idempotency_key"])
        .returning(ImportJob.id)
    ).all()
    jobs = session.scalars(
        select(ImportJob)
        .where(ImportJob.idempotency_key.in_([r["idempotency_key"] for r in rows]))
        .order_by(ImportJob.id)
    ).all()
    # Re-submitting a URL whose job failed puts it back in the queue with a fresh budget.
    for job in jobs:
        if job.status == JobStatus.failed and job.draft is None:
            job.status, job.attempts, job.last_error = JobStatus.pending, 0, None
    session.flush()
    return ImportResponse(jobs=[JobOut.model_validate(j) for j in jobs], created=len(inserted))


@app.get("/imports", response_model=list[JobOut])
def list_imports(
    session: SessionDep, status: JobStatus | None = None, limit: Annotated[int, Query(le=200)] = 50
) -> list[ImportJob]:
    query = select(ImportJob).order_by(ImportJob.id.desc()).limit(limit)
    if status:
        query = query.where(ImportJob.status == status)
    return list(session.scalars(query))


@app.get("/drafts", response_model=list[DraftOut])
def list_drafts(
    session: SessionDep, status: DraftStatus = DraftStatus.pending_review, limit: Annotated[int, Query(le=200)] = 100
) -> list[DraftOut]:
    drafts = session.scalars(
        select(Draft)
        .options(joinedload(Draft.job))
        .where(Draft.status == status)
        .order_by(Draft.confidence, Draft.id)
        .limit(limit)
    )
    return [to_out(d) for d in drafts]


@app.patch("/drafts/{draft_id}", response_model=DraftOut)
def edit_draft(draft_id: int, body: DraftEdit, session: SessionDep, reviewer: Reviewer) -> DraftOut:
    draft = load_for_update(session, draft_id)
    check(draft, body.version)
    for field in ("title", "category", "attributes"):
        value = getattr(body, field)
        if value is not None:
            setattr(draft, field, value)
    draft.reviewed_by = reviewer
    session.flush()  # bumps version via version_id_col
    return to_out(draft)


@app.post("/drafts/{draft_id}/approve", response_model=DraftOut)
def approve(draft_id: int, body: Decision, session: SessionDep, reviewer: Reviewer) -> DraftOut:
    draft = load_for_update(session, draft_id)
    check(draft, body.version)
    _publish(session, draft, reviewer)
    return to_out(draft)


@app.post("/drafts/{draft_id}/reject", response_model=DraftOut)
def reject(draft_id: int, body: Decision, session: SessionDep, reviewer: Reviewer) -> DraftOut:
    draft = load_for_update(session, draft_id)
    check(draft, body.version)
    draft.status, draft.reviewed_by = DraftStatus.rejected, reviewer
    session.flush()
    return to_out(draft)


@app.post("/drafts/bulk-approve", response_model=BulkResult)
def bulk_approve(body: BulkApprove, session: SessionDep, reviewer: Reviewer) -> BulkResult:
    """Approves what is still current; reports the rest instead of failing the batch."""
    wanted = {item.id: item.version for item in body.items}
    drafts = session.scalars(
        select(Draft)
        .options(joinedload(Draft.job))
        .where(Draft.id.in_(wanted))
        .order_by(Draft.id)
        .with_for_update(of=Draft)
    ).all()
    approved, conflicts = [], [i for i in wanted if i not in {d.id for d in drafts}]
    for draft in drafts:
        if draft.version == wanted[draft.id] and draft.status == DraftStatus.pending_review:
            _publish(session, draft, reviewer)
            approved.append(draft.id)
        else:
            conflicts.append(draft.id)
    return BulkResult(approved=approved, conflicts=sorted(conflicts))


def _publish(session: Session, draft: Draft, reviewer: str) -> None:
    session.add(
        Product(
            draft_id=draft.id,
            title=draft.title,
            category=draft.category,
            attributes=draft.attributes,
            source_url=draft.job.source_url,
            published_by=reviewer,
        )
    )
    draft.status, draft.reviewed_by = DraftStatus.approved, reviewer
    session.flush()


@app.get("/products")
def list_products(session: SessionDep, limit: Annotated[int, Query(le=200)] = 50) -> list[dict]:
    rows = session.scalars(select(Product).order_by(Product.id.desc()).limit(limit))
    return [
        {
            "id": p.id,
            "title": p.title,
            "category": p.category,
            "source_url": p.source_url,
            "published_by": p.published_by,
        }
        for p in rows
    ]
