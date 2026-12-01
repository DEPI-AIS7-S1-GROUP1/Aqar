"""Tests for listings API endpoints.

Tests verify:
1. Filters are passed correctly to the repository
2. Invalid price range returns 422
3. Missing listing ID returns 404
"""

import pytest
from fastapi.testclient import TestClient
from unittest.mock import Mock

from app.contracts import Listing, ListingPage, SearchQuery
from app.main import app
from app.services.registry import get_listing_repo

client = TestClient(app, raise_server_exceptions=False)


class TestListingsSearch:
    """Test GET /api/v1/listings with filters and pagination."""

    def test_filters_passed_to_repository(self):
        """Verify all query parameters are correctly passed to the repository."""
        # Setup mock
        mock_repo = Mock()
        mock_repo.search.return_value = ListingPage(
            items=[], total=0, limit=12, offset=0
        )

        # Override dependency
        app.dependency_overrides[get_listing_repo] = lambda: mock_repo

        try:
            # Make request with all filters
            response = client.get(
                "/api/v1/listings",
                params={
                    "area": "new_cairo",
                    "developer": "SODIC",
                    "min_price": 1000000.0,
                    "max_price": 2000000.0,
                    "frequency": "monthly",
                    "limit": 20,
                    "offset": 10,
                },
            )

            # Verify response
            assert response.status_code == 200

            # Verify repository was called with correct parameters
            mock_repo.search.assert_called_once()
            call_args = mock_repo.search.call_args

            # Check SearchQuery
            query = call_args[0][0]
            assert isinstance(query, SearchQuery)
            assert query.area == "new_cairo"
            assert query.developer == "SODIC"
            assert query.min_price_egp == 1000000.0
            assert query.max_price_egp == 2000000.0
            assert query.frequency == "monthly"

            # Check pagination
            assert call_args[1]["limit"] == 20
            assert call_args[1]["offset"] == 10
        finally:
            app.dependency_overrides.clear()

    def test_area_normalization(self):
        """Verify area parameter is normalized using area_synonyms."""
        mock_repo = Mock()
        mock_repo.search.return_value = ListingPage(
            items=[], total=0, limit=12, offset=0
        )

        app.dependency_overrides[get_listing_repo] = lambda: mock_repo

        try:
            # Use Arabic area name that should normalize to "new_cairo"
            response = client.get(
                "/api/v1/listings",
                params={"area": "القاهرة الجديدة"},
            )

            assert response.status_code == 200

            # Verify normalized area was passed to repository
            mock_repo.search.assert_called_once()
            query = mock_repo.search.call_args[0][0]
            assert query.area == "new_cairo"
        finally:
            app.dependency_overrides.clear()

    def test_unknown_area_returns_empty_results(self):
        """Verify unknown area name returns empty results, not an error."""
        mock_repo = Mock()

        app.dependency_overrides[get_listing_repo] = lambda: mock_repo

        try:
            response = client.get(
                "/api/v1/listings",
                params={"area": "unknown-area-123"},
            )

            # Should return 200 with empty results
            assert response.status_code == 200
            data = response.json()
            assert data["items"] == []
            assert data["total"] == 0

            # Repository should NOT be called for unknown areas
            mock_repo.search.assert_not_called()
        finally:
            app.dependency_overrides.clear()

    def test_pagination_defaults(self):
        """Verify default pagination values."""
        mock_repo = Mock()
        mock_repo.search.return_value = ListingPage(
            items=[], total=0, limit=12, offset=0
        )

        app.dependency_overrides[get_listing_repo] = lambda: mock_repo

        try:
            response = client.get("/api/v1/listings")

            assert response.status_code == 200

            # Verify defaults: limit=12, offset=0
            call_args = mock_repo.search.call_args
            assert call_args[1]["limit"] == 12
            assert call_args[1]["offset"] == 0
        finally:
            app.dependency_overrides.clear()


class TestInvalidPriceRange:
    """Test invalid price range validation."""

    def test_invalid_price_range_returns_422(self):
        """Verify min_price > max_price returns 422 error."""
        mock_repo = Mock()

        app.dependency_overrides[get_listing_repo] = lambda: mock_repo

        try:
            response = client.get(
                "/api/v1/listings",
                params={
                    "min_price": 2000000.0,
                    "max_price": 1000000.0,
                },
            )

            assert response.status_code == 422
            data = response.json()
            # FastAPI validation errors go through error envelope
            assert "error" in data
            assert "min_price" in data["error"]["message"].lower()

            # Repository should NOT be called
            mock_repo.search.assert_not_called()
        finally:
            app.dependency_overrides.clear()

    def test_equal_prices_allowed(self):
        """Verify min_price = max_price is allowed."""
        mock_repo = Mock()
        mock_repo.search.return_value = ListingPage(
            items=[], total=0, limit=12, offset=0
        )

        app.dependency_overrides[get_listing_repo] = lambda: mock_repo

        try:
            response = client.get(
                "/api/v1/listings",
                params={
                    "min_price": 1500000.0,
                    "max_price": 1500000.0,
                },
            )

            assert response.status_code == 200
        finally:
            app.dependency_overrides.clear()


class TestGetListingById:
    """Test GET /api/v1/listings/{id}."""

    def test_missing_listing_returns_404(self):
        """Verify missing listing ID returns 404 with error envelope."""
        mock_repo = Mock()
        mock_repo.get.return_value = None

        app.dependency_overrides[get_listing_repo] = lambda: mock_repo

        try:
            response = client.get("/api/v1/listings/NONEXISTENT-ID")

            # Verify 404 status
            assert response.status_code == 404

            # Verify error envelope structure
            data = response.json()
            assert "error" in data, "Response must contain 'error' object"

            error = data["error"]
            assert "code" in error, "Error must contain 'code' field"
            assert "message" in error, "Error must contain 'message' field"
            assert "request_id" in error, "Error must contain 'request_id' field"

            # Verify error details
            assert error["code"] == "not_found"
            assert "NONEXISTENT-ID" in error["message"]
        finally:
            app.dependency_overrides.clear()

    def test_existing_listing_returns_200(self):
        """Verify existing listing returns 200 with listing data."""
        from datetime import datetime, timezone

        mock_listing = Listing(
            listing_id="TEST-001",
            source_url="https://example.com/test",
            collected_at=datetime.now(timezone.utc),
            collected_by="Test",
            verified_by=None,
            area="new_cairo",
            developer="Test Developer",
            price_egp=1500000.0,
            area_sqm=120.0,
            delivery_date=None,
            down_payment_pct=10.0,
            years=10,
            frequency="monthly",
            delivery_payment_pct=None,
            maintenance_pct=None,
            notes=None,
        )

        mock_repo = Mock()
        mock_repo.get.return_value = mock_listing

        app.dependency_overrides[get_listing_repo] = lambda: mock_repo

        try:
            response = client.get("/api/v1/listings/TEST-001")

            assert response.status_code == 200
            data = response.json()
            assert data["listing_id"] == "TEST-001"
            assert data["area"] == "new_cairo"
            assert data["price_egp"] == 1500000.0
        finally:
            app.dependency_overrides.clear()


class TestListAreas:
    """Test GET /api/v1/listings/meta/areas."""

    def test_areas_endpoint_returns_canonical_list(self):
        """Verify /meta/areas returns all 6 canonical areas."""
        response = client.get("/api/v1/listings/meta/areas")

        assert response.status_code == 200
        data = response.json()

        # Should return a list
        assert isinstance(data, list)

        # Should have 6 areas
        assert len(data) == 6

        # Verify structure of each area
        area_ids = [area["id"] for area in data]
        expected_ids = [
            "new_cairo",
            "sheikh_zayed",
            "october_6",
            "new_capital",
            "mostakbal_city",
            "north_coast_ras_el_hekma",
        ]

        assert set(area_ids) == set(expected_ids)

        # Verify each area has name_en
        for area in data:
            assert "id" in area
            assert "name_en" in area
            assert isinstance(area["name_en"], str)
            assert len(area["name_en"]) > 0


class TestResponseContracts:
    """Test response contracts match ListingPage and Listing models."""

    def test_listing_page_structure(self):
        """Verify ListingPage response has correct structure."""
        from datetime import datetime, timezone

        mock_listing = Listing(
            listing_id="TEST-001",
            source_url="https://example.com/test",
            collected_at=datetime.now(timezone.utc),
            collected_by="Test",
            verified_by=None,
            area="new_cairo",
            developer="Test Developer",
            price_egp=1500000.0,
            area_sqm=120.0,
            delivery_date=None,
            down_payment_pct=10.0,
            years=10,
            frequency="monthly",
            delivery_payment_pct=None,
            maintenance_pct=None,
            notes=None,
        )

        mock_repo = Mock()
        mock_repo.search.return_value = ListingPage(
            items=[mock_listing], total=1, limit=12, offset=0
        )

        app.dependency_overrides[get_listing_repo] = lambda: mock_repo

        try:
            response = client.get("/api/v1/listings")

            assert response.status_code == 200
            data = response.json()

            # Verify ListingPage structure
            assert "items" in data
            assert "total" in data
            assert "limit" in data
            assert "offset" in data

            assert isinstance(data["items"], list)
            assert data["total"] == 1
            assert data["limit"] == 12
            assert data["offset"] == 0
        finally:
            app.dependency_overrides.clear()

    def test_unknown_values_as_null(self):
        """Verify unknown values are null, never 0."""
        from datetime import datetime, timezone

        mock_listing = Listing(
            listing_id="TEST-001",
            source_url="https://example.com/test",
            collected_at=datetime.now(timezone.utc),
            collected_by="Test",
            verified_by=None,
            area="new_cairo",
            developer="Test Developer",
            price_egp=1500000.0,
            area_sqm=120.0,
            delivery_date=None,
            down_payment_pct=10.0,
            years=10,
            frequency="monthly",
            delivery_payment_pct=None,
            maintenance_pct=None,
            notes=None,
            title=None,
            unit_type=None,
            bedrooms=None,
            image_urls=None,
            image_credit=None,
        )

        mock_repo = Mock()
        mock_repo.get.return_value = mock_listing

        app.dependency_overrides[get_listing_repo] = lambda: mock_repo

        try:
            response = client.get("/api/v1/listings/TEST-001")

            assert response.status_code == 200
            data = response.json()

            # Verify unknown values are null, not 0
            assert data["delivery_date"] is None
            assert data["delivery_payment_pct"] is None
            assert data["maintenance_pct"] is None
            assert data["notes"] is None
            assert data["verified_by"] is None
        finally:
            app.dependency_overrides.clear()
