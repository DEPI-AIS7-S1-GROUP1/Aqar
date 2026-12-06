"""Listings API endpoints.

Provides property listing search, detail view, and area enumeration.
Implements S2-M2-04 task requirements.
"""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from app.agent.normalize import normalize_area
from app.contracts import Listing, ListingPage, SearchQuery
from app.core.auth import is_broker_request, public_listing
from app.services.interfaces import ListingRepo
from app.services.registry import get_listing_repo

logger = logging.getLogger(__name__)

router = APIRouter()

# Canonical areas from area_synonyms.json
CANONICAL_AREAS = [
    "new_cairo",
    "sheikh_zayed",
    "october_6",
    "new_capital",
    "mostakbal_city",
    "north_coast_ras_el_hekma",
    "maadi",
]


class AreaInfo(BaseModel):
    """Area information for GET /areas."""

    id: str = Field(..., description="Canonical area ID")
    name_en: str = Field(..., description="English display name")


class ErrorEnvelope(BaseModel):
    """Standard error response envelope."""

    error: dict[str, str] = Field(..., description="Error details")


@router.get(
    "",
    response_model=ListingPage,
    summary="Search listings",
    description="Search property listings with filters and pagination. Area names are normalized using the synonym table.",
    responses={
        200: {"description": "Listings retrieved successfully"},
        422: {"description": "Invalid parameters (e.g., min_price > max_price)"},
    },
    tags=["listings"],
)
def search_listings(
    area: Annotated[str | None, Query(description="Area name (normalized)")] = None,
    developer: Annotated[str | None, Query(description="Developer name")] = None,
    min_price: Annotated[
        float | None, Query(description="Minimum price in EGP", ge=0)
    ] = None,
    max_price: Annotated[
        float | None, Query(description="Maximum price in EGP", ge=0)
    ] = None,
    frequency: Annotated[
        str | None, Query(description="Payment frequency", pattern="^(monthly|quarterly)$")
    ] = None,
    limit: Annotated[int, Query(description="Results per page", ge=1, le=100)] = 12,
    offset: Annotated[int, Query(description="Offset for pagination", ge=0)] = 0,
    repo: Annotated[ListingRepo, Depends(get_listing_repo)] = None,
    broker: Annotated[bool, Depends(is_broker_request)] = False,
) -> ListingPage:
    """Search property listings with filters and pagination."""
    # Validate price range
    if min_price is not None and max_price is not None and min_price > max_price:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="min_price cannot be greater than max_price",
        )

    # Normalize area parameter
    normalized_area = None
    if area:
        normalized_area = normalize_area(area)
        if normalized_area is None:
            logger.warning(f"Unknown area name: {area}")
            # Return empty results for unknown areas instead of error
            return ListingPage(items=[], total=0, limit=limit, offset=offset)

    # Build search query
    query = SearchQuery(
        area=normalized_area,
        developer=developer,
        min_price_egp=min_price,
        max_price_egp=max_price,
        frequency=frequency,
    )

    # Execute search
    result = repo.search(query, limit=limit, offset=offset)

    logger.info(
        f"Listings search: area={normalized_area}, developer={developer}, "
        f"min_price={min_price}, max_price={max_price}, frequency={frequency}, "
        f"total={result.total}"
    )

    if broker:
        return result
    # notes are internal (data-team remarks, photo links): brokers only.
    return result.model_copy(update={"items": [public_listing(item) for item in result.items]})


@router.get(
    "/{listing_id}",
    response_model=Listing,
    summary="Get listing by ID",
    description="Retrieve a single property listing by its ID.",
    responses={
        200: {"description": "Listing found"},
        404: {
            "description": "Listing not found",
            "model": ErrorEnvelope,
        },
    },
    tags=["listings"],
)
def get_listing(
    listing_id: str,
    repo: Annotated[ListingRepo, Depends(get_listing_repo)] = None,
    broker: Annotated[bool, Depends(is_broker_request)] = False,
) -> Listing:
    """Get a single listing by ID."""
    listing = repo.get(listing_id)

    if listing is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Listing {listing_id} not found",
        )

    logger.info(f"Retrieved listing: {listing_id}")
    # notes are internal (data-team remarks, photo links): brokers only.
    return listing if broker else public_listing(listing)


@router.get(
    "/meta/areas",
    response_model=list[AreaInfo],
    summary="List available areas",
    description="Get the list of canonical areas supported by the system.",
    responses={
        200: {"description": "Areas list retrieved"},
    },
    tags=["listings"],
)
def list_areas() -> list[AreaInfo]:
    """List all canonical areas."""
    # Map canonical IDs to display names
    area_names = {
        "new_cairo": "New Cairo",
        "sheikh_zayed": "Sheikh Zayed",
        "october_6": "6th of October",
        "new_capital": "New Administrative Capital",
        "mostakbal_city": "Mostakbal City",
        "north_coast_ras_el_hekma": "North Coast – Ras El Hekma",
        "maadi": "Maadi",
    }

    return [
        AreaInfo(id=area_id, name_en=area_names.get(area_id, area_id))
        for area_id in CANONICAL_AREAS
    ]
