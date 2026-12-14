# AqarAI

AI sales assistant for Egyptian real estate brokerage companies.

A customer chats in Egyptian Arabic. The assistant finds out what they need (area, budget, unit
type, bedrooms, delivery date), shows matching units with real payment plans and an
affordability check, answers questions about areas and developers from cited guides, scores the
lead, and hands hot leads to a human broker with a short brief. Brokers work from a dashboard:
lead list, lead detail, takeover, chat and analytics.

## Architecture

```
Next.js frontend (frontend/)            customer chat, listings, compare, broker dashboard
        │  HTTPS, JSON, JWT
        ▼
FastAPI backend (backend/app)           /api/v1/... auth, conversations, listings, finance, broker, rag
        │
        ├── LangGraph agent (app/agent)     extract → validate → score → route →
        │                                   ask | match | answer | handoff → respond
        ├── RAG (app/rag)                   area guides + developer profiles (data/docs),
        │                                   Gemini embeddings, answers carry source chips
        ├── Finance calculator (app/finance) developer payment schedule, NPV, ROI, affordability
        ├── Services (app/services)          registry picks a real or a fake implementation
        │                                   per USE_REAL_* switch
        ▼
PostgreSQL 16 + pgvector                 listings, payment plans, users, conversations, messages,
                                         leads, events, handoffs, rag_chunks (Alembic migrations)
Redis (optional)                         search cache; the app works without it
LLM: Gemini (default) or Groq            through the OpenAI-compatible API (app/agent/llm.py)
```

Rules that hold everywhere:

* **Unknown is `null`, never `0`.** A zero means the customer or the source really said zero.
* **No invented numbers.** Every number in an AI reply comes from the database, the calculator
  or a confirmed answer of the customer; a guard (`app/agent/nodes/guard.py`) rejects the rest.
* **Contracts first.** `backend/app/contracts.py` is the shared shape of the API, mirrored in
  `frontend/lib/types.ts`.

## Run it locally

You need Docker, Python 3.11 and Node 20+.

### 1. Database and Redis

```bash
cp .env.example .env          # fill in values; never commit .env
cd infra && docker compose up -d db redis
```

The compose database is `postgresql://aqarai:aqarai@localhost:5433/aqarai` (local dev
credentials, not a secret). `docker compose up --build` also starts the API in a container.

### 2. Backend

```bash
cd backend
python -m venv .venv
.venv/Scripts/activate        # Windows;  source .venv/bin/activate on macOS/Linux
pip install -r requirements.txt

export DATABASE_URL=postgresql://aqarai:aqarai@localhost:5433/aqarai
alembic upgrade head          # creates every table (single head: 0008)
python scripts/seed_users.py  # optional: demo broker/customer users (needs *_PASSWORD vars)
uvicorn app.main:app --reload --port 8000
```

Load the data (from the repo root, with `DATABASE_URL` set):

```bash
python scripts/ingest_listings.py path/to/AqarAI_listings.xlsx   # listings + payment plans
python scripts/ingest_docs.py --check                           # read + chunk the guides only
python scripts/ingest_docs.py                                   # embed guides into rag_chunks (needs GEMINI_API_KEY)
```

Both scripts are idempotent: running them again changes only what changed.

### 3. Frontend

```bash
cd frontend
npm install
cp .env.example .env.local    # NEXT_PUBLIC_API_URL=http://localhost:8000
npm run dev                   # http://localhost:3000
```

Leave `NEXT_PUBLIC_API_URL` empty (or set `NEXT_PUBLIC_USE_MOCKS=true`) to run the frontend on
its built-in mocks (`frontend/lib/mock/`) without a backend.

## Environment variables

Names only. Real values come by private message and live in `.env` (never committed).
See `.env.example`, `backend/.env.example` and `frontend/.env.example`.

### Backend

| Variable | What it does |
|----------|--------------|
| `DATABASE_URL` | Postgres URL (`postgresql://…`). Used by the API, Alembic and the ingest scripts. |
| `REDIS_URL` | Redis URL for the search cache. Optional: without Redis the cache is skipped. |
| `JWT_SECRET` | Key that signs login tokens. Required in production; a warning is logged when empty. |
| `CORS_ORIGINS` | Comma-separated origins allowed to call the API, e.g. the Vercel URL. |
| `LLM_PROVIDER` | `gemini` (default when empty), `openai` or `groq`. |
| `GEMINI_API_KEY` | Gemini key (chat and embeddings). |
| `GEMINI_MODEL` | Optional chat model override. Default `gemini-3.5-flash`. |
| `GEMINI_EMBED_MODEL` | Embedding model for RAG. Default `gemini-embedding-001`. |
| `GROQ_API_KEY` | Groq key, when `LLM_PROVIDER=groq`. |
| `GROQ_MODEL` | Optional Groq model override. Default `llama-3.3-70b-versatile`. |
| `OPENAI_API_KEY` | OpenAI key, when `LLM_PROVIDER=openai`. |
| `OPENAI_MODEL` | Optional OpenAI model override. Default `gpt-4.1-mini`. Compare providers with `python scripts/eval_feedback.py`. |
| `RAG_MIN_SCORE` | Drop RAG hits below this similarity (0–1). Empty = keep all. |
| `RAG_DOCS_DIR` | Folder of guides. Default `data/docs`. |
| `RAG_EMBEDDER` | `gemini` (default when a key is set) or `hash` (offline, for tests). |
| `RUN_MIGRATIONS` | `1` = the container runs `alembic upgrade head` before starting (`backend/start.sh`). |
| `PORT` | Port the container listens on (Render sets it). Default 8000. |
| `USE_REAL_*` | Service switches, see below. |
| `BROKER1_PASSWORD`, `BROKER2_PASSWORD`, `CUSTOMER1_PASSWORD`, `CUSTOMER2_PASSWORD` | Only for `scripts/seed_users.py`. |
| `TEST_DATABASE_URL` | Only for tests: a throwaway database the live migration tests may wipe. |
| `NEON_DATABASE_URL`, `UPSTASH_REDIS_URL` | Deploy reference only; the code reads `DATABASE_URL` / `REDIS_URL`. |

Docker compose (`infra/`) also reads `DB_PORT` (5433), `REDIS_PORT` (6379) and `API_PORT` (8000).

### Frontend

| Variable | What it does |
|----------|--------------|
| `NEXT_PUBLIC_API_URL` | Backend origin only, no trailing slash and **without** `/api/v1` (the client adds it). Empty = mocks. |
| `NEXT_PUBLIC_USE_MOCKS` | `true` forces the in-browser mocks even when an API URL is set. |

## Service switches (`USE_REAL_*`)

Every backend service has a real implementation and a fake one with the same interface
(`app/services/interfaces.py`). `app/services/registry.py` picks one per switch. A switch is
**on** when its value is `1`, `true` or `yes` (any case); anything else, or unset, is off (fake).

| Switch | Real implementation | Needs |
|--------|--------------------|-------|
| `USE_REAL_LISTINGS` | `app/db/listing_repo.py` | `DATABASE_URL`, ingested listings |
| `USE_REAL_FINANCE` | `app/finance/service.py` | nothing |
| `USE_REAL_RAG` | `app/rag/search.py` (pgvector + Gemini) | `DATABASE_URL`, `GEMINI_API_KEY`, `ingest_docs.py` run |
| `USE_REAL_CONVERSATIONS` | `app/services/conversation_store.py` | `DATABASE_URL` |
| `USE_REAL_LEADS` | `app/db/lead_store.py`, broker lead list, analytics | `DATABASE_URL` |
| `USE_REAL_AGENT` | `app/agent/graph.py` (`RealAgent`) | `LLM_PROVIDER` + its key |

The fakes need no database or key, so the whole app and test suite run offline.

## Tests and lint

Same commands as CI (`.github/workflows/ci.yml`), from the repo root:

```bash
ruff check backend
pytest backend/tests
```

Tests that need Postgres skip themselves when `DATABASE_URL` / `TEST_DATABASE_URL` are not set.
To run them too, start a `pgvector/pgvector:pg16` database and:

```bash
export DATABASE_URL=postgresql://user:pass@localhost:5432/aqar           # migrated: alembic upgrade head
export TEST_DATABASE_URL=postgresql://user:pass@localhost:5432/aqar_test # separate DB, gets wiped
pytest backend/tests
```

CI runs both, with a pgvector Postgres service. Frontend checks:

```bash
cd frontend && npm run lint && npm run build
```

## Team

| Member | Area |
|--------|------|
| Manal | Contracts owner (`backend/app/contracts.py`), lead models |
| Member 1 | RAG: guides in `data/docs`, `app/rag`, `scripts/ingest_docs.py` |
| Member 2 | Auth, conversations API and store, core (config, DB session, errors, cache) |
| Member 3 | Listings data and ingest, listing repo, Alembic migrations and merges |
| Member 4 | LangGraph agent (`app/agent`): extraction, scoring, routing, answers, handoff |
| Member 5 | Finance calculator, lead store, broker API and analytics, deploy |

## Contracts change rule

Any change to `backend/app/contracts.py` after the `contracts-v1` tag needs approval from Manal
and one more member, and the version must be bumped (v1.1, v1.2, ...). The current version is
`CONTRACTS_VERSION` at the top of `contracts.py` (now `v2.4`: `explain` intent, `ConfirmedSlots.budget_total_egp`, `ChatMessage.quick_replies`).

## Deploy

Render (API, Docker), Neon (Postgres + pgvector), Upstash (Redis) and Vercel (frontend):
see [docs/deploy.md](docs/deploy.md) and the open issues in [docs/deploy-gaps.md](docs/deploy-gaps.md).
