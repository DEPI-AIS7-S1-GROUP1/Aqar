import os
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

pytestmark = pytest.mark.skipif(
    not os.getenv("DATABASE_URL"), reason="needs DATABASE_URL (use a Neon branch)"
)

# Absolute path, so the test works from the repo root (CI) as well as from backend/.
BACKEND = Path(__file__).resolve().parents[2]

NEW_COLUMNS = {"title", "unit_type", "bedrooms", "image_urls", "image_credit"}


def listing_columns(engine):
    return {c["name"] for c in inspect(engine).get_columns("listings")}


def test_upgrade_then_downgrade():
    config = Config(str(BACKEND / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND / "app" / "db" / "migrations"))
    engine = create_engine(os.environ["DATABASE_URL"])

    # Start from exactly 0001 (other tests may have left the database at head with a
    # bumped data_meta counter), so 0003 is applied fresh.
    command.upgrade(config, "0001")
    command.downgrade(config, "0001")
    command.upgrade(config, "0003")
    assert NEW_COLUMNS <= listing_columns(engine)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT data_version FROM data_meta")).scalar() == 0

    command.downgrade(config, "0001")
    assert not (NEW_COLUMNS & listing_columns(engine))
    assert "data_meta" not in inspect(engine).get_table_names()

    command.upgrade(config, "head")  # leave the database fully upgraded for later tests