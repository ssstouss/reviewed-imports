import os
from pathlib import Path

os.environ.setdefault("RI_DATABASE_URL", "postgresql+psycopg://postgres:postgres@localhost:5432/reviewed_imports_test")

import fakeredis  # noqa: E402
import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.api import app, get_budget  # noqa: E402
from app.db import get_engine, session_scope  # noqa: E402
from app.fetcher import FixtureFetcher  # noqa: E402
from app.models import ImportJob  # noqa: E402
from app.ratelimit import ImportBudget  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures" / "pages.json"


@pytest.fixture(scope="session", autouse=True)
def schema():
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    command.downgrade(config, "base")
    command.upgrade(config, "head")
    yield


@pytest.fixture(autouse=True)
def clean():
    with get_engine().begin() as conn:
        conn.execute(text("truncate products, drafts, import_jobs restart identity cascade"))
    yield


@pytest.fixture
def fetcher():
    return FixtureFetcher(FIXTURES)


@pytest.fixture
def budget():
    return ImportBudget(fakeredis.FakeRedis(), limit=5, window_seconds=60)


@pytest.fixture
def client(budget):
    app.dependency_overrides[get_budget] = lambda: budget
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture
def make_job():
    def make(url: str, **fields) -> int:
        with session_scope() as s:
            job = ImportJob(idempotency_key=url, source_url=url, **fields)
            s.add(job)
            s.flush()
            return job.id

    return make
