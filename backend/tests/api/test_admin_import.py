"""S2-M3-03 import endpoint tests.

The wrong-type test needs no database. The other two write to Postgres,
so they only run when DATABASE_URL is set, and they delete their rows after.
"""

import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from app.db.importer import database_url
from app.main import app

client = TestClient(app)
URL = "/api/v1/admin/listings/import"
NEEDS_DB = pytest.mark.skipif(not os.getenv("DATABASE_URL"), reason="needs DATABASE_URL")

HEADER = (
    "listing_id,source_url,collected_at,collected_by,area,developer,"
    "price_egp,area_sqm,delivery_date,down_payment_pct,years,frequency\n"
)
GOOD_1 = "TEST-IMP-1,https://example.com/1,2026-11-24T00:00:00Z,M3,المعادي,Test Import Dev,\"3,948,000\",84,Q2 2028,10,8,Monthly\n"
GOOD_2 = "TEST-IMP-2,https://example.com/2,2026-11-24T00:00:00Z,M3,New Cairo,Test Import Dev,5000000,120,2029,,,\n"
BAD_AREA = "TEST-IMP-3,https://example.com/3,2026-11-24T00:00:00Z,M3,Atlantis,Test Import Dev,4000000,90,,,,\n"
BAD_PRICE = "TEST-IMP-4,https://example.com/4,2026-11-24T00:00:00Z,M3,Maadi,Test Import Dev,,90,,,,\n"


def upload_csv(*lines: str):
    """Send the header + lines as a CSV file, the way Excel saves it (with a BOM)."""
    content = ("﻿" + HEADER + "".join(lines)).encode("utf-8")
    return client.post(URL, files={"file": ("listings.csv", content, "text/csv")})


def current_data_version(engine) -> int:
    with engine.connect() as conn:
        return conn.execute(text("SELECT data_version FROM data_meta WHERE id = 1")).scalar_one()


def delete_test_rows(engine):
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM listings WHERE listing_id LIKE 'TEST-IMP-%'"))
        conn.execute(text("DELETE FROM developers WHERE name = 'Test Import Dev'"))


@pytest.fixture
def engine():
    engine = create_engine(database_url())
    delete_test_rows(engine)   # in case an earlier run stopped half way
    yield engine
    delete_test_rows(engine)


def test_wrong_file_type_is_400():
    response = client.post(URL, files={"file": ("listings.pdf", b"not a sheet", "application/pdf")})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "bad_request"


@NEEDS_DB
def test_good_file_is_imported_and_data_version_bumped(engine):
    version_before = current_data_version(engine)

    response = upload_csv(GOOD_1, GOOD_2)

    assert response.status_code == 200
    report = response.json()
    assert report["accepted"] == 2
    assert report["rejected"] == 0
    assert report["errors"] == []
    assert report["data_version"] == version_before + 1


@NEEDS_DB
def test_file_with_two_bad_rows_imports_the_good_row(engine):
    response = upload_csv(GOOD_1, BAD_AREA, BAD_PRICE)

    assert response.status_code == 200
    report = response.json()
    assert report["accepted"] == 1
    assert report["rejected"] == 2
    # The header is row 1, so the bad rows are rows 3 and 4 of the file.
    assert "row 3: area unknown ('Atlantis')" in report["errors"]
    assert "row 4: price_egp missing" in report["errors"]