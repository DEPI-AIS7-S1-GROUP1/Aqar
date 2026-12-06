"""FastAPI entry point.

S0-T2-1 only adds /health so the compose healthcheck has something to call.
Real routes (e.g. /conversations in S1-T8-2) go under app/api/v1.
"""

import logging
from contextlib import asynccontextmanager

from anyio import to_thread
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi

from app.api.v1 import router as api_v1_router
from app.core.config import settings
from app.core.errors import register_exception_handlers
from app.core.middleware import RequestTrackingMiddleware
from app.core.privacy import install_log_redaction
from app.services.registry import warm_up_agent

# Before anything logs: mask emails and remove phone numbers in every log record.
install_log_redaction()

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # The agent (and its checkpoint tables) is ready before the first chat request.
    try:
        await to_thread.run_sync(warm_up_agent)
    except Exception as exc:  # noqa: BLE001  the first request will try again
        logger.warning("agent warm-up failed: %s", type(exc).__name__)
    yield


app = FastAPI(
    lifespan=lifespan,
    title="AqarAI API",
    description="""
AqarAI provides a comprehensive real estate platform with AI-powered property search and management.

    """,
    version="1.0.0",
    contact={
        "name": "AqarAI Support",
        "email": "support@aqarai.com",
    },
    license_info={
        "name": "MIT",
    },
    openapi_tags=[
        {
            "name": "auth",
            "description": "User authentication and authorization",
        },
        {
            "name": "health",
            "description": "Service health and monitoring",
        },
    ],
)

# Custom OpenAPI schema to add security definitions
def custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema
    
    openapi_schema = get_openapi(
        title=app.title,
        version=app.version,
        description=app.description,
        routes=app.routes,
    )
    
    # Add JWT Bearer security scheme
    openapi_schema["components"]["securitySchemes"] = {
        "BearerAuth": {
            "type": "http",
            "scheme": "bearer",
            "bearerFormat": "JWT",
            "description": "JWT token authentication. Format: Bearer &lt;token&gt;",
        }
    }
    
    app.openapi_schema = openapi_schema
    return app.openapi_schema

app.openapi = custom_openapi

# Register exception handlers first (before middleware)
register_exception_handlers(app)

# Configure CORS middleware
# Must be added before other middleware to work correctly
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)

# Register request tracking middleware
app.add_middleware(RequestTrackingMiddleware)

# Include versioned API router
app.include_router(api_v1_router)


@app.get(
    "/health",
    tags=["health"],
    summary="Service health check",
    description="Returns service status. Does not verify database or cache connectivity.",
)
def health() -> dict[str, str]:
    """Check if the API service is responding to requests."""
    return {"status": "ok"}
