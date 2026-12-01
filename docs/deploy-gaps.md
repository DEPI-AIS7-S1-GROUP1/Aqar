# S2-M5-07 deploy gap list

State checked on `origin/main` = `c196053` (1 Dec 2026, after PR #91).
"Verified" = I read the code or ran a command. "Not verified" = depends on something I could not run (Docker, Render, Neon).

## Blockers (nothing deploys until these are fixed)

| # | Gap | Evidence | Owner / fix |
|---|-----|----------|-------------|
| 1 | ~~Merge conflict markers in `backend/app/api/v1/__init__.py`.~~ Fixed in PR #91. CI did not catch it because CI was already red from `ruff`, so a red run meant nothing. | Verified: `py_compile` and a grep for markers are clean on `c196053`. | Done. Keeping CI green (gap 15) is what stops this next time. |
| 2 | Three Alembic heads: `0002`, `0004`, `0005` (0004 and 0005 do not chain on 0002). `alembic upgrade head` fails with "Multiple head revisions". | Verified by reading `revision` / `down_revision` in `versions/`. Member 3's `0006` is not on main yet. | Member 3 runs `alembic merge heads` on integration day (sprint rule). Until then use `alembic upgrade heads` (already in `start.sh`). |
| 3 | `GET /api/v1/metrics` does not exist. `app.core.metrics` (Member 2) is not on main. | Verified: no `metrics` module; the router lines are commented out. | Member 2. Analytics (S2-M5-06) already returns `None` for latency and cache without it. |
| 15 | CI is red on `main`: `ruff check backend` fails (103 errors, 92 auto-fixable), so `pytest` never runs. Behind it, 4 tests fail (fixture validator and the 0001 contract test, fixed on `fix/S2-M5-ci-own-files`) and `tests/test_auth.py` needs a Postgres the workflow does not start (10 errors). | Verified locally with Python 3.11 and the same commands as the workflow. | Member 5 fixes his files; Member 2 runs `ruff check backend --fix`, fixes the 11 manual ones, and adds a Postgres service to CI or skips DB tests without `TEST_DATABASE_URL`. |

## Missing for deploy (my task)

| # | Gap | Status |
|---|-----|--------|
| 4 | `/health` exists but is shallow (no DB check). | Good for Render's health check (does not wake Neon). Proposal: add `/health/ready` with `SELECT 1` for the smoke test only. Not implemented (`main.py` belongs to Member 2). |
| 5 | Dockerfile did not copy `alembic.ini`, so migrations could not run in the container. It also ignored `$PORT` and ran as root. | Fixed in this branch (`backend/Dockerfile`, `backend/start.sh`). Not verified: no Docker in the cloud session. Run `docker compose -f infra/docker-compose.yml up --build` before pushing. |
| 6 | No `render.yaml`. | Draft added (root). |
| 7 | Env vars were scattered across 3 `.env.example` files with different names. | Root `.env.example` now lists the deploy names. `backend/.env.example` still says `USE_REAL_*=false` but the code only accepts the string `1`. Setting `true` silently keeps the fake. Fix the example, or make `registry.py` parse booleans. |
| 8 | `JWT_SECRET` defaults to empty and only warns. In production that means anyone can forge a broker token. | Proposal: fail at startup when `JWT_SECRET` is empty and `ENV=production`. Needs Member 2 (auth owner). `render.yaml` uses `generateValue`, so it is set on Render regardless. |
| 9 | CORS is a fixed list from `CORS_ORIGINS`. Vercel preview URLs change every deploy, so previews will be blocked. | Demo only needs the production Vercel URL. Set it exactly (scheme + host, no trailing slash). |
| 10 | `REDIS_URL` is in config but no code uses Redis and `redis` is not in `requirements.txt`. | So Upstash is not needed for `/health` day. Create the account only when Member 2's cache lands. Upstash needs a `rediss://` URL. |
| 11 | Frontend: if `NEXT_PUBLIC_API_URL` is missing at build time the site silently runs in mock mode (`lib/api.ts`). A "deployed" site could look fine while talking to no backend. | Set it in Vercel before the first build, and make U2 (login) the check that proves the real API is used. `NEXT_PUBLIC_*` is baked at build: changing it needs a redeploy. |
| 12 | Seed users: `scripts/seed_users.py` needs 4 passwords from env and creates `broker1@aqar.com` etc. For the live demo, run it once against Neon from your laptop with demo-only passwords. | Never commit the passwords. |
| 13 | RAG docs live in `data/docs` outside the Docker context (`backend/`). Do not ingest on Render. Run `python scripts/ingest_docs.py` from your laptop with `DATABASE_URL` pointing at Neon. | Needs `GEMINI_API_KEY`. Not verified. |
| 14 | `requirements.txt` is unpinned and contains `pytest` and `ruff`. A rebuild on deploy day can pull a new major version. | Proposal: `pip freeze` after CI is green, as `requirements.lock`. Not done here (needs a Python 3.11 env). |

## Render free plan: sleeping risk (verify on the dashboard)

- My understanding (not verified here, the search returned titles only): a free web service spins down after about 15 minutes without traffic and the next request waits roughly 30 to 60 seconds. Check [Render free tier](https://render.com/docs/free) and the instance-hours limit.
- Neon free also suspends the database when idle (about 5 minutes, [Neon docs](https://neon.com/docs/connect/connection-pooling)); the first query after that is slower. `pool_pre_ping=True` in `core/db.py` already handles dropped connections.
- Keep-warm, in order of effort:
  1. Demo day: open `https://<api>/health` 2 minutes before, then log in once (this also wakes Neon). This is the task sheet's rule.
  2. Free external pinger (UptimeRobot or cron-job.org) on `/health` every 10 minutes during demo week only. It keeps Render awake but not Neon (the check is shallow on purpose). Check the monthly free-hours limit before leaving it on 24/7.
  3. Fallback from the sheet: local Docker demo plus the backup video.

## Decisions I need from you

1. Migrate on container start (`RUN_MIGRATIONS=1`, current draft) or only from your laptop? Start-time is simpler but adds seconds to every wake-up and two instances could race. Laptop is safer for the first run on Neon. Recommended: laptop for the first run, then keep `RUN_MIGRATIONS=1` (a no-op when up to date).
2. Neon URL type: use the direct (non-pooled) URL for Alembic. Use pooled for the app only if you see "too many connections"; psycopg3 prepared statements with PgBouncer are a known source of errors (not verified).
