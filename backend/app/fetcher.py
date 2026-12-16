"""Fetching the source page.

Errors are split into two kinds because the worker treats them differently:
`TransientFetchError` is retried with backoff, `PermanentFetchError` fails the job
immediately (retrying a 404 only wastes the budget).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Protocol

import httpx


@dataclass(frozen=True)
class Page:
    url: str
    title: str
    description: str = ""
    attributes: dict[str, str] = field(default_factory=dict)


class TransientFetchError(Exception):
    pass


class PermanentFetchError(Exception):
    pass


class Fetcher(Protocol):
    def fetch(self, url: str) -> Page: ...


class _MetaParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.meta: dict[str, str] = {}
        self._in_title = False
        self.title = ""

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "title":
            self._in_title = True
        elif tag == "meta" and a.get("content"):
            key = a.get("property") or a.get("name")
            if key:
                self.meta[key.lower()] = a["content"]

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data


class HttpFetcher:
    """Reads OpenGraph/product meta tags from a public product page."""

    def __init__(self, timeout: float = 10.0) -> None:
        self.client = httpx.Client(
            timeout=timeout, follow_redirects=True, headers={"User-Agent": "reviewed-imports/0.1"}
        )

    def fetch(self, url: str) -> Page:
        try:
            response = self.client.get(url)
        except httpx.TransportError as error:
            raise TransientFetchError(str(error)) from error
        if response.status_code in (408, 429) or response.status_code >= 500:
            raise TransientFetchError(f"HTTP {response.status_code}")
        if response.status_code >= 400:
            raise PermanentFetchError(f"HTTP {response.status_code}")
        parser = _MetaParser()
        parser.feed(response.text)
        m = parser.meta
        title = (m.get("og:title") or parser.title).strip()
        if not title:
            raise PermanentFetchError("page has no title")
        return Page(
            url=url,
            title=title[:200],
            description=m.get("og:description", ""),
            attributes={k.split(":", 1)[1]: v for k, v in m.items() if k.startswith("product:")},
        )


class FixtureFetcher:
    """Serves pages from a JSON file: used by tests and the docker-compose demo."""

    def __init__(self, path: str | Path) -> None:
        self.pages = json.loads(Path(path).read_text(encoding="utf-8"))

    def fetch(self, url: str) -> Page:
        entry = self.pages.get(url)
        if entry is None:
            raise PermanentFetchError("not found")
        if entry.get("error") == "transient":
            raise TransientFetchError("upstream timed out")
        return Page(
            url=url,
            title=entry["title"],
            description=entry.get("description", ""),
            attributes=entry.get("attributes", {}),
        )
