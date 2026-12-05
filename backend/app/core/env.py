"""Load the repo-root .env into the process environment.

Called at app startup (app/core/config.py), by Alembic (migrations/env.py) and by the
scripts in scripts/, so a new terminal needs no manual ``export``.

* Variables already set in the environment win (``override=False``): on Render the
  dashboard values are the real ones, and the container has no .env at all.
* ``AQARAI_LOAD_DOTENV=0`` turns it off. backend/tests/conftest.py sets it, so the test
  suite never picks up a real (e.g. Neon) DATABASE_URL from a developer's .env.
"""

from __future__ import annotations

import os
from pathlib import Path

# backend/app/core/env.py -> repo root
REPO_ROOT = Path(__file__).resolve().parents[3]


def load_repo_env(path: Path | None = None) -> bool:
    """Load ``path`` (default: <repo root>/.env). True when a file was loaded."""
    if os.getenv("AQARAI_LOAD_DOTENV", "1").strip() == "0":
        return False
    env_file = path if path is not None else REPO_ROOT / ".env"
    if not env_file.is_file():
        return False
    from dotenv import load_dotenv

    return load_dotenv(env_file, override=False)
