#!/bin/sh
# S2-M5-07 container entrypoint. Same script for docker compose and Render.
# RUN_MIGRATIONS=1 applies Alembic migrations before the API starts.
# Migration 0007 merged the Sprint 2 heads, so there is exactly one head.
set -e

if [ "${RUN_MIGRATIONS:-0}" = "1" ]; then
  echo "start.sh: running alembic upgrade head"
  alembic upgrade head
fi

exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}"
