"""S1-T2-1 Alembic environment. Reads the database URL from DATABASE_URL only."""

import os
import sys
from pathlib import Path

from alembic import context
from sqlalchemy import create_engine, pool

# backend/ on the path, then the repo-root .env (variables already set win).
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from app.core.env import load_repo_env

load_repo_env()

config = context.config


def database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL is not set (see .env.example)")
    # Use the psycopg 3 driver for plain postgresql:// URLs (Neon and docker compose style).
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


def run_migrations_offline() -> None:
    context.configure(url=database_url(), literal_binds=True,
                      dialect_opts={"paramstyle": "named"})
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(database_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
