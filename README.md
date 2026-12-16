# reviewed-imports

Background import jobs that turn product URLs into AI-generated catalog drafts, which
reach the catalog only after a person approves them.

It is a public rebuild of the import pipeline I built for a commerce site, whose code is private. The write-up on why it is shaped this way: [Taking catalog imports out of the request](https://ssstouss.com/notes/catalog-pipeline).

**Stack:** FastAPI · SQLAlchemy 2 · PostgreSQL · Celery + RabbitMQ · Redis · React + TypeScript · Zod · Docker Compose

![Review queue](docs/review-queue.png)

This is a standalone, generic rebuild of a workflow I designed for a commerce catalog
in production: scraping and classification moved out of web requests into workers,
and model output kept behind human review. No code from that system is included. The
repository exists to show the design decisions and how they are tested.

## What it does

1. A reviewer submits product URLs. The API records one `import_jobs` row per URL and returns `202` right away.
2. An outbox dispatcher publishes due jobs to RabbitMQ.
3. A Celery worker fetches the page, classifies it, validates the result and stores a **draft**.
4. Reviewers edit, approve or reject drafts in the React workspace. Only an approval writes to `products`.

```mermaid
flowchart LR
  UI[React review UI] -->|POST /imports| API[FastAPI]
  API -->|one transaction| DB[(PostgreSQL<br/>import_jobs)]
  API -. budget .-> R[(Redis)]
  D[Outbox dispatcher] -->|SELECT … SKIP LOCKED| DB
  D -->|publish| MQ[[RabbitMQ]]
  MQ --> W[Celery worker]
  W -->|advisory lock, draft| DB
  UI -->|approve with version| API -->|draft → product| DB
```

## Design decisions

| Problem | Decision | Where |
|---|---|---|
| The API commits a job but crashes before publishing it, or the broker is down | **Transactional outbox:** the API only writes a row; a dispatcher publishes due rows. A broker failure leaves the job `pending`. | `app/outbox.py` |
| The broker delivers a message twice, possibly at the same moment | **At-least-once handling:** a PostgreSQL advisory lock per job, a terminal-state check after taking it, and a unique `drafts.job_id` as the last guard | `app/pipeline.py` |
| A worker dies mid-job | `acks_late` makes the broker redeliver; jobs stuck in `dispatched`/`running` are re-published after a timeout | `app/worker.py`, `app/outbox.py` |
| Retries that live only in broker memory disappear on restart | Retries go back through the outbox: `pending` + `next_attempt_at` with exponential backoff, capped attempts. A 404 fails immediately instead of spending retries | `app/pipeline.py`, `app/fetcher.py` |
| Remote calls holding database transactions open | Fetch and classify run *between* two short transactions; only the advisory lock spans them | `app/pipeline.py` |
| Model output that is malformed or invents categories | Parsed and validated with Pydantic before any write. Invalid output is a failed attempt, never a partial draft | `app/classifier.py` |
| Two reviewers editing the same draft | **Optimistic concurrency:** every edit and decision carries the version it was based on. A stale request gets `409` with the current draft, which the UI shows in place | `app/api.py`, `frontend/src/state.ts` |
| Bulk approval where some items changed meanwhile | Approves what is still current and reports conflicts, rather than failing the whole batch | `POST /drafts/bulk-approve` |
| Several API processes sharing one import budget | Fixed-window counter in Redis; `INCR` + `EXPIRE` in one Lua script so the key always expires | `app/ratelimit.py` |
| Backend responses drifting from what the UI expects | Every response is parsed with Zod at the client boundary | `frontend/src/api.ts` |

## Run it

```bash
docker compose up --build
# UI   http://localhost:5173
# API  http://localhost:8000/docs
```

The compose worker reads pages from `backend/tests/fixtures/pages.json` (`RI_FIXTURES`) so the demo needs no network.
Try `https://shop.example/items/wool-coat`, `…/mystery` (low confidence), `…/flaky` (retries, then fails) and `…/gone` (fails permanently).

## Tests

```bash
cd backend && pip install -e ".[dev]" && pytest      # needs PostgreSQL; set RI_DATABASE_URL
cd frontend && npm ci && npm test && npm run typecheck
bash scripts/smoke.sh                                 # against a running compose stack
```

The backend tests run against real PostgreSQL, because the guarantees depend on its locking. They cover:
- duplicate and concurrent deliveries
- broker outages during dispatch
- `SKIP LOCKED` between dispatchers
- retry exhaustion versus permanent failures
- invalid model output
- version conflicts and partial bulk approval
- the shared rate limit

CI runs lint, both test suites, an `alembic check` to confirm the migrations match the models, and an end-to-end smoke test against the full compose stack.

## Deliberate limits

- **Authentication is out of scope:** an `X-Reviewer` header stands in for the signed-in user.
- **The default classifier is a deterministic keyword baseline**, so the pipeline is testable offline. A model-backed classifier only needs to implement `Classifier.classify` and return text that `parse_model_output` accepts.
- **The fetcher reads OpenGraph/product meta tags** from public pages. It does not render JavaScript or get past bot protection, by design.
- **Approving publishes to a local `products` table.** Syncing to a storefront would be another outbox consumer.

## License

MIT
