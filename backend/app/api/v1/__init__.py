"""API v1 router.

Central router for all /api/v1 endpoints.
Individual feature routers are registered here as they are implemented.
"""

from app.api.v1 import admin_import, auth, broker, conversations, events, finance, listings
from fastapi import APIRouter

# Create the main v1 router
router = APIRouter(prefix="/api/v1")

# Register feature routers
router.include_router(auth.router, prefix="/auth", tags=["auth"])
router.include_router(conversations.router, prefix="/conversations", tags=["conversations"])
router.include_router(listings.router, prefix="/listings", tags=["listings"])
router.include_router(broker.router, prefix="/broker", tags=["broker"])
router.include_router(finance.router)  # /listings/{id}/plans and /compare
router.include_router(events.router, prefix="/events", tags=["events"])
router.include_router(admin_import.router, prefix="/admin/listings", tags=["admin"])

# Future router registrations:
# When implementing new features, import and include their routers here:
#
# from app.api.v1 import metrics
# router.include_router(metrics.router, prefix="/metrics", tags=["metrics"])
