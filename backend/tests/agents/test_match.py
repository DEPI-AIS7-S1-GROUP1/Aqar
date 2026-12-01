from datetime import datetime, timezone
from types import SimpleNamespace

from app.agent.nodes.match import build_search_query, match_node
from app.contracts import (
    AffordabilityEntry,
    LeadState,
    Listing,
    ListingPage,
    PaymentPlan,
    SearchQuery,
    Slot,
    Slots,
)


def _listing(listing_id: str, price: float) -> Listing:
    return Listing(
        listing_id=listing_id,
        source_url="https://example.test/unit",
        collected_at=datetime.now(timezone.utc),
        collected_by="fixture",
        area="new_cairo",
        developer="developer-test",
        price_egp=price,
        area_sqm=100,
        down_payment_pct=10,
        years=5,
        frequency="monthly",
    )


def _lead(slots: Slots | None = None, **kwargs) -> LeadState:
    return LeadState(conversation_id="conversation-test", lead_id="lead-test", slots=slots or Slots(), **kwargs)


class Repo:
    def __init__(self, listings, statuses=None):
        self.listings = {item.listing_id: item for item in listings}
        self.statuses = statuses or {}
        self.queries = []
        self.plans_called = []

    def search(self, query: SearchQuery, limit=12, offset=0):
        self.queries.append(query)
        selected = list(self.listings.values())
        if query.area:
            selected = [item for item in selected if item.area == query.area]
        if query.max_price_egp is not None:
            selected = [item for item in selected if item.price_egp <= query.max_price_egp]
        return ListingPage(items=selected, total=len(selected), limit=limit, offset=offset)

    def get(self, listing_id):
        return self.listings.get(listing_id)

    def plans_for(self, listing_id):
        self.plans_called.append(listing_id)
        return [PaymentPlan(plan_id=f"plan-{listing_id}", years=5, frequency="monthly")]


class Finance:
    def __init__(self, statuses):
        self.statuses = statuses
        self.build_calls = []
        self.affordability_calls = []

    def build_plan(self, listing, plan):
        self.build_calls.append((listing.listing_id, plan.plan_id))
        return SimpleNamespace(listing_id=listing.listing_id, plan_id=plan.plan_id)

    def affordability(self, slots, plan):
        self.affordability_calls.append((slots, plan.listing_id, plan.plan_id))
        status = self.statuses[plan.listing_id]
        return SimpleNamespace(
            listing_id=plan.listing_id,
            to_entry=lambda: AffordabilityEntry(
                listing_id=plan.listing_id, plan_id=plan.plan_id, status=status
            ),
        )


def _deps(repo, finance):
    return SimpleNamespace(repo=repo, finance=finance)


def test_search_query_uses_only_confirmed_customer_slots():
    slots = Slots(
        areas=Slot(value=["new_cairo"], confirmed=True),
        budget_total_egp=Slot(value=3_000_000, confirmed=False),
        monthly_capacity_egp=Slot(value=25_000, confirmed=True),
    )
    query = build_search_query(slots)
    assert query.area == "new_cairo"
    assert query.max_price_egp is None


def test_relaxed_search_clears_area_and_preserves_confirmed_budget():
    listing = _listing("unit-a", 2_500_000)
    repo = Repo([listing])
    finance = Finance({"unit-a": "fit"})
    lead = _lead(Slots(
        areas=Slot(value=["different_area"], confirmed=True),
        budget_total_egp=Slot(value=3_000_000, confirmed=True),
    ))

    result = match_node({"lead_state": lead}, deps=_deps(repo, finance))

    assert [query.area for query in repo.queries] == ["different_area", None]
    assert [query.max_price_egp for query in repo.queries] == [3_000_000, 3_000_000]
    assert result["card_listing_ids"] == ["unit-a"]


def test_finance_is_called_and_results_saved_on_lead_state():
    listing = _listing("unit-a", 2_500_000)
    repo, finance = Repo([listing]), Finance({"unit-a": "fit"})
    slots = Slots(monthly_capacity_egp=Slot(value=30_000, confirmed=True))
    result = match_node({"lead_state": _lead(slots)}, deps=_deps(repo, finance))

    assert finance.build_calls == [("unit-a", "plan-unit-a")]
    assert len(finance.affordability_calls) == 1
    assert result["lead_state"].affordability == [
        AffordabilityEntry(listing_id="unit-a", plan_id="plan-unit-a", status="fit")
    ]
    assert result["lead_state"].shown_listing_ids == ["unit-a"]


def test_ranking_prefers_status_then_price_caps_at_three_and_deduplicates():
    listings = [
        _listing("fit-high", 900), _listing("fit-low", 100),
        _listing("tight", 10), _listing("unknown", 1),
        _listing("not-fit", 0),
    ]
    repo = Repo(listings)
    finance = Finance({"fit-high": "fit", "fit-low": "fit", "tight": "tight", "unknown": "unknown", "not-fit": "not_fit"})
    result = match_node({"lead_state": _lead()}, deps=_deps(repo, finance))

    assert result["card_listing_ids"] == ["fit-low", "fit-high", "tight"]
    assert len(result["card_listing_ids"]) == 3
    assert len(set(result["card_listing_ids"])) == 3
    assert set(result["card_listing_ids"]).issubset(repo.listings)


def test_specific_not_fit_property_is_excluded_with_number_free_explanation():
    listings = [_listing("requested", 1), _listing("alternative", 2)]
    repo = Repo(listings)
    finance = Finance({"requested": "not_fit", "alternative": "fit"})
    result = match_node(
        {"lead_state": _lead(), "requested_listing_id": "requested"},
        deps=_deps(repo, finance),
    )

    assert "requested" not in result["card_listing_ids"]
    assert result["card_listing_ids"] == ["alternative"]
    assert result["reply_text"]
    assert not any(character.isdigit() for character in result["reply_text"])


def test_invalid_repository_ids_are_never_returned():
    class InvalidRepo(Repo):
        def search(self, query, limit=12, offset=0):
            return ListingPage(items=[_listing("missing", 10)], total=1, limit=limit, offset=offset)

    repo = InvalidRepo([])
    result = match_node({"lead_state": _lead()}, deps=_deps(repo, Finance({})))
    assert result["card_listing_ids"] == []
