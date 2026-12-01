#!/bin/sh
# S2-M5-07 container entrypoint. Same script for docker compose and Render.
# RUN_MIGRATIONS=1 applies Alembic migrations before the API starts.
# "heads" (plural) is deliberate: main has several heads until Member 3 runs
# "alembic merge heads". After the merge it can be changed back to "head".
set -e

if [ "${RUN_MIGRATIONS:-0}" = "1" ]; then
  echo "start.sh: running alembic upgrade heads"
  alembic upgrade heads
fi

exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}"
