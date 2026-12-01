"""S2-M3-04: the real ListingRepo, reading the listings and payment_plans tables.

Used when USE_REAL_LISTINGS=1 (see app/services/registry.py).
Unknown values stay None: a unit with unknown bedrooms does NOT match
"bedrooms_min=2", and we never turn NULL into 0.
"""

from sqlalchemy import Engine, text

from app.contracts import Listing, ListingPage, PaymentPlan, SearchQuery

LISTING_COLUMNS = ", ".join(Listing.model_fields)
PLAN_COLUMNS = ", ".join(PaymentPlan.model_fields)

# Relaxation steps, tried in this order when a search finds nothing.
DROP_BEDROOMS = "drop_bedrooms"
WIDEN_PRICE = "widen_price_10pct"
DROP_DELIVERY = "drop_delivery"


def build_where(q: SearchQuery) -> tuple[str, dict]:
    """Turn a SearchQuery into a SQL WHERE clause and its parameters.
    A filter is used only when its value is not None (0 is a real value)."""
    conditions = ["TRUE"]
    params = {}

    areas = q.areas
    if areas is None and q.area is not None:
        areas = [q.area]
    if areas:
        conditions.append("area = ANY(:areas)")
        params["areas"] = areas
    if q.developer is not None:
        conditions.append("developer = :developer")
        params["developer"] = q.developer
    if q.min_price_egp is not None:
        conditions.append("price_egp >= :min_price")
        params["min_price"] = q.min_price_egp
    if q.max_price_egp is not None:
        conditions.append("price_egp <= :max_price")
        params["max_price"] = q.max_price_egp
    if q.frequency is not None:
        conditions.append("frequency = :frequency")
        params["frequency"] = q.frequency
    if q.delivery_before is not None:
        conditions.append("delivery_date <= :delivery_before")
        params["delivery_before"] = q.delivery_before
    if q.bedrooms_min is not None:
        conditions.append("bedrooms >= :bedrooms_min")
        params["bedrooms_min"] = q.bedrooms_min
    if q.unit_type is not None:
        conditions.append("unit_type = :unit_type")
        params["unit_type"] = q.unit_type

    return " AND ".join(conditions), params


class RealListingRepo:
    def __init__(self, engine: Engine | None = None):
        if engine is None:
            from app.core.db import get_engine  # only connect when really used
            engine = get_engine()
        self.engine = engine

    def search(self, q: SearchQuery, limit: int = 12, offset: int = 0) -> ListingPage:
        where, params = build_where(q)
        with self.engine.connect() as conn:
            total = conn.execute(
                text(f"SELECT COUNT(*) FROM listings WHERE {where}"), params
            ).scalar_one()
            rows = conn.execute(
                text(
                    f"SELECT {LISTING_COLUMNS} FROM listings WHERE {where} "
                    "ORDER BY price_egp, listing_id LIMIT :limit OFFSET :offset"
                ),
                {**params, "limit": limit, "offset": offset},
            ).mappings().all()
        items = [Listing(**row) for row in rows]
        return ListingPage(items=items, total=total, limit=limit, offset=offset)

    def search_relaxed(
        self, q: SearchQuery, limit: int = 12, offset: int = 0
    ) -> tuple[ListingPage, str | None]:
        """For the agent. Returns the page and the last relaxation step used
        (None = the exact search already found units). Steps add up."""
        page = self.search(q, limit, offset)
        if page.total > 0:
            return page, None

        q = q.model_copy(update={"bedrooms_min": None})
        page = self.search(q, limit, offset)
        if page.total > 0:
            return page, DROP_BEDROOMS

        wider = {}
        if q.min_price_egp is not None:
            wider["min_price_egp"] = q.min_price_egp * 0.9
        if q.max_price_egp is not None:
            wider["max_price_egp"] = q.max_price_egp * 1.1
        q = q.model_copy(update=wider)
        page = self.search(q, limit, offset)
        if page.total > 0:
            return page, WIDEN_PRICE

        q = q.model_copy(update={"delivery_before": None})
        page = self.search(q, limit, offset)
        return page, DROP_DELIVERY  # may still be empty: total tells the agent

    def get(self, listing_id: str) -> Listing | None:
        with self.engine.connect() as conn:
            row = conn.execute(
                text(f"SELECT {LISTING_COLUMNS} FROM listings WHERE listing_id = :id"),
                {"id": listing_id},
            ).mappings().first()
        return Listing(**row) if row else None

    def plans_for(self, listing_id: str) -> list[PaymentPlan]:
        with self.engine.connect() as conn:
            rows = conn.execute(
                text(
                    f"SELECT {PLAN_COLUMNS} FROM payment_plans "
                    "WHERE listing_id = :id ORDER BY plan_id"
                ),
                {"id": listing_id},
            ).mappings().all()
        return [PaymentPlan(**row) for row in rows]