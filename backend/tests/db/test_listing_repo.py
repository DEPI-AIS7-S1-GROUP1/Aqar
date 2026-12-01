"""S2-M3-04: 10 search cases with expected listing ids.

Runs only on a local test database (DATABASE_URL), never on the shared Neon DB.
The fixture inserts TEST-LR-* units and deletes them afterwards.
"""

import os
from datetime import date

import pytest
from sqlalchemy import text

from app.contracts import SearchQuery
from app.db.listing_repo import RealListingRepo

pytestmark = pytest.mark.skipif(
    not os.getenv("DATABASE_URL"), reason="needs DATABASE_URL (local test DB)"
)

# Made-up area ids, so real imported listings never mix into these results.
# listing_id, area, price, delivery_date, bedrooms, unit_type
UNITS = [
    ("TEST-LR-01", "test_lr_east", 3_000_000, date(2027, 6, 30), 2, "apartment"),
    ("TEST-LR-02", "test_lr_east", 4_500_000, date(2028, 12, 31), 3, "apartment"),
    ("TEST-LR-03", "test_lr_east", 8_000_000, date(2029, 6, 30), 4, "villa"),
    ("TEST-LR-04", "test_lr_west", 2_500_000, date(2027, 3, 31), 1, "apartment"),
    ("TEST-LR-05", "test_lr_west", 5_200_000, None, 3, "townhouse"),
    ("TEST-LR-06", "test_lr_south", 6_000_000, date(2026, 12, 31), None, "apartment"),
    ("TEST-LR-07", "test_lr_south", 3_900_000, date(2028, 6, 30), 2, None),
    ("TEST-LR-08", "test_lr_far", 2_000_000, date(2030, 12, 31), 2, "apartment"),
]


@pytest.fixture(scope="module")
def repo():
    repo = RealListingRepo()
    with repo.engine.begin() as conn:
        conn.execute(text("DELETE FROM payment_plans WHERE listing_id LIKE 'TEST-LR-%'"))
        conn.execute(text("DELETE FROM listings WHERE listing_id LIKE 'TEST-LR-%'"))
        conn.execute(text(
            "INSERT INTO developers (name) VALUES ('Test LR Dev') ON CONFLICT DO NOTHING"))
        for listing_id, area, price, delivery, bedrooms, unit_type in UNITS:
            conn.execute(
                text(
                    "INSERT INTO listings (listing_id, source_url, collected_at, collected_by,"
                    " area, developer, price_egp, area_sqm, delivery_date, down_payment_pct,"
                    " years, frequency, bedrooms, unit_type) VALUES (:id, 'https://example.com',"
                    " now(), 'tests', :area, 'Test LR Dev', :price, 100, :delivery, 10, 8,"
                    " 'monthly', :bedrooms, :unit_type)"
                ),
                {"id": listing_id, "area": area, "price": price, "delivery": delivery,
                 "bedrooms": bedrooms, "unit_type": unit_type},
            )
        conn.execute(text(
            "INSERT INTO payment_plans (plan_id, listing_id, down_payment_pct,"
            " down_payment_source, years, frequency)"
            " VALUES ('TEST-LR-01-1', 'TEST-LR-01', 10, 'pct', 8, 'monthly')"))
    yield repo
    with repo.engine.begin() as conn:
        conn.execute(text("DELETE FROM payment_plans WHERE listing_id LIKE 'TEST-LR-%'"))
        conn.execute(text("DELETE FROM listings WHERE listing_id LIKE 'TEST-LR-%'"))


def ids(page):
    # only our test units, in the order the repo returned them
    return [item.listing_id for item in page.items if item.listing_id.startswith("TEST-LR-")]


CASES = [
    # 1. one area, cheapest first
    (SearchQuery(areas=["test_lr_east"]), ["TEST-LR-01", "TEST-LR-02", "TEST-LR-03"]),
    # 2. area IN (two areas)
    (SearchQuery(areas=["test_lr_south", "test_lr_west"]),
     ["TEST-LR-04", "TEST-LR-07", "TEST-LR-05", "TEST-LR-06"]),
    # 3. old single `area` field still works (used by the API)
    (SearchQuery(area="test_lr_far"), ["TEST-LR-08"]),
    # 4. price range
    (SearchQuery(min_price_egp=3_000_000, max_price_egp=4_500_000),
     ["TEST-LR-01", "TEST-LR-07", "TEST-LR-02"]),
    # 5. delivery_before: unknown delivery date (LR-05) is not matched
    (SearchQuery(delivery_before=date(2027, 6, 30)),
     ["TEST-LR-04", "TEST-LR-01", "TEST-LR-06"]),
    # 6. bedrooms_min: unknown bedrooms (LR-06) is not treated as 0 or matched
    (SearchQuery(bedrooms_min=3), ["TEST-LR-02", "TEST-LR-05", "TEST-LR-03"]),
    # 7. bedrooms_min=0 is a real filter value: everything with known bedrooms
    (SearchQuery(areas=["test_lr_south"], bedrooms_min=0), ["TEST-LR-07"]),
    # 8. unit_type: unknown type (LR-07) is not matched
    (SearchQuery(areas=["test_lr_south"], unit_type="apartment"), ["TEST-LR-06"]),
    # 9. all filters together
    (SearchQuery(areas=["test_lr_east", "test_lr_west"], max_price_egp=5_000_000,
                 delivery_before=date(2029, 1, 1), bedrooms_min=2, unit_type="apartment"),
     ["TEST-LR-01", "TEST-LR-02"]),
    # 10. nothing matches
    (SearchQuery(areas=["test_lr_far"], max_price_egp=1_000_000), []),
]


@pytest.mark.parametrize(("query", "expected"), CASES)
def test_search_cases(repo, query, expected):
    assert ids(repo.search(query, limit=100)) == expected


def test_total_and_paging(repo):
    page = repo.search(SearchQuery(areas=["test_lr_east"]), limit=2, offset=1)
    assert page.total == 3
    assert ids(page) == ["TEST-LR-02", "TEST-LR-03"]
    assert (page.limit, page.offset) == (2, 1)


def test_relax_not_needed(repo):
    page, step = repo.search_relaxed(SearchQuery(areas=["test_lr_east"]))
    assert step is None
    assert page.total == 3


def test_relax_drops_bedrooms(repo):
    page, step = repo.search_relaxed(SearchQuery(areas=["test_lr_west"], bedrooms_min=5))
    assert step == "drop_bedrooms"
    assert ids(page) == ["TEST-LR-04", "TEST-LR-05"]


def test_relax_widens_price(repo):
    # 1,900,000 * 1.1 = 2,090,000 -> now reaches LR-08 (2,000,000)
    page, step = repo.search_relaxed(SearchQuery(areas=["test_lr_far"], max_price_egp=1_900_000))
    assert step == "widen_price_10pct"
    assert ids(page) == ["TEST-LR-08"]


def test_relax_drops_delivery(repo):
    page, step = repo.search_relaxed(
        SearchQuery(areas=["test_lr_far"], delivery_before=date(2027, 1, 1)))
    assert step == "drop_delivery"
    assert ids(page) == ["TEST-LR-08"]


def test_get_and_plans(repo):
    assert repo.get("TEST-LR-01").price_egp == 3_000_000
    assert repo.get("TEST-LR-06").bedrooms is None
    assert repo.get("NO-SUCH-ID") is None
    assert [p.plan_id for p in repo.plans_for("TEST-LR-01")] == ["TEST-LR-01-1"]
    assert repo.plans_for("TEST-LR-02") == []