"""Turning a fetched page into a draft.

The classifier is an interface so the pipeline can be tested deterministically and a
model provider can be swapped in. Whatever a model returns is validated against
`DraftProposal` before it touches the database: invalid output is a failed attempt,
never a half-filled draft.
"""

from __future__ import annotations

import json
import re
from typing import Protocol

from pydantic import BaseModel, Field, ValidationError, field_validator

from .fetcher import Page

CATEGORIES = ("outerwear", "knitwear", "shirts", "trousers", "dresses", "shoes", "accessories", "other")


class DraftProposal(BaseModel):
    title: str = Field(min_length=2, max_length=200)
    category: str
    attributes: dict[str, str] = Field(default_factory=dict, max_length=20)
    confidence: float = Field(ge=0, le=1)

    @field_validator("category")
    @classmethod
    def known_category(cls, value: str) -> str:
        value = value.strip().lower()
        if value not in CATEGORIES:
            raise ValueError(f"unknown category {value!r}")
        return value


class ClassificationError(Exception):
    """The model answered, but the answer is unusable. Retrying may help."""


class Classifier(Protocol):
    name: str

    def classify(self, page: Page) -> DraftProposal: ...


def parse_model_output(raw: str) -> DraftProposal:
    """Accept JSON, optionally wrapped in a ```json fence, and validate it."""
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip())
    try:
        return DraftProposal.model_validate(json.loads(text))
    except (json.JSONDecodeError, ValidationError) as error:
        raise ClassificationError(f"model output rejected: {error}") from error


KEYWORDS = {
    "outerwear": ("coat", "jacket", "parka", "trench", "blazer"),
    "knitwear": ("sweater", "cardigan", "knit", "jumper"),
    "shirts": ("shirt", "blouse", "tee", "t-shirt", "polo"),
    "trousers": ("trouser", "jeans", "pants", "chino"),
    "dresses": ("dress", "gown"),
    "shoes": ("boot", "sneaker", "loafer", "shoe", "sandal"),
    "accessories": ("bag", "belt", "scarf", "hat", "wallet"),
}


class KeywordClassifier:
    """Deterministic baseline used in tests and when no model key is configured."""

    name = "keyword-v1"

    def classify(self, page: Page) -> DraftProposal:
        haystack = f"{page.title} {page.description}".lower()
        scores = {cat: sum(word in haystack for word in words) for cat, words in KEYWORDS.items()}
        best, hits = max(scores.items(), key=lambda kv: kv[1])
        attributes = {k: v for k, v in page.attributes.items() if v}
        if hits == 0:
            return DraftProposal(title=page.title, category="other", attributes=attributes, confidence=0.2)
        return DraftProposal(
            title=page.title, category=best, attributes=attributes, confidence=min(0.95, 0.55 + 0.2 * hits)
        )
