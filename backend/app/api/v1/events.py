"""Event endpoints (S2-M5-03): POST /api/v1/events/listing-view.

Any signed-in user (customer or broker). The body is only ``{"listing_id": "..."}``.
The row stores the listing id, the opaque user id and the time: no personal data.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field

from app.core.auth import get_current_user
from app.db.listing_views import ListingViewStore, get_listing_view_store
from app.services.interfaces import ListingRepo
from app.services.registry import get_listing_repo

router = APIRouter()


class ListingViewRequest(BaseModel):
    listing_id: str = Field(min_length=1, max_length=64)


@router.post(
    "/listing-view",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Record that a user opened a unit page",
    tags=["events"],
)
def record_listing_view(
    body: ListingViewRequest,
    user: Annotated[dict[str, str], Depends(get_current_user)],
    repo: Annotated[ListingRepo, Depends(get_listing_repo)],
    store: Annotated[ListingViewStore, Depends(get_listing_view_store)],
) -> Response:
    if repo.get(body.listing_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Listing {body.listing_id} not found",
        )
    store.record(body.listing_id, user["user_id"])
    return Response(status_code=status.HTTP_204_NO_CONTENT)
