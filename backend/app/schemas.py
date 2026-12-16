from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, HttpUrl

from .classifier import CATEGORIES
from .models import DraftStatus, JobStatus


class ImportRequest(BaseModel):
    urls: list[HttpUrl] = Field(min_length=1, max_length=50)


class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    source_url: str
    status: JobStatus
    attempts: int
    last_error: str | None
    created_at: datetime


class ImportResponse(BaseModel):
    jobs: list[JobOut]
    created: int


class DraftOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    job_id: int
    source_url: str
    title: str
    category: str
    attributes: dict[str, str]
    confidence: float
    model: str
    status: DraftStatus
    version: int
    reviewed_by: str | None
    low_confidence: bool


class DraftEdit(BaseModel):
    version: int
    title: str | None = Field(default=None, min_length=2, max_length=200)
    category: str | None = Field(default=None, pattern="^(" + "|".join(CATEGORIES) + ")$")
    attributes: dict[str, str] | None = None


class Decision(BaseModel):
    version: int


class BulkItem(BaseModel):
    id: int
    version: int


class BulkApprove(BaseModel):
    items: list[BulkItem] = Field(min_length=1, max_length=100)


class BulkResult(BaseModel):
    approved: list[int]
    conflicts: list[int]
