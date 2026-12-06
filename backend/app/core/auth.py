"""Authentication and authorization utilities.

Provides JWT token generation, password hashing, and FastAPI dependencies
for protecting routes with authentication and role-based access control.
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from passlib.context import CryptContext
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.db import get_session

logger = logging.getLogger(__name__)

# Password hashing context using bcrypt
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# Bearer token security scheme for FastAPI
security = HTTPBearer()
# Same scheme for public routes: no token is fine (returns None instead of 401).
optional_security = HTTPBearer(auto_error=False)

# JWT configuration
JWT_ALGORITHM = "HS256"
JWT_EXPIRY_HOURS = 24


def hash_password(password: str) -> str:
    """Hash a plain text password using bcrypt.
    
    Args:
        password: Plain text password to hash
        
    Returns:
        Hashed password string suitable for database storage
    """
    return pwd_context.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a plain text password against a hashed password.
    
    Args:
        plain_password: Plain text password to verify
        hashed_password: Hashed password from database
        
    Returns:
        True if password matches, False otherwise
    """
    return pwd_context.verify(plain_password, hashed_password)


def create_access_token(user_id: str, role: str) -> str:
    """Create a JWT access token with user_id and role claims.
    
    Token expires after JWT_EXPIRY_HOURS (24 hours).
    Uses HS256 algorithm with JWT_SECRET from environment.
    
    Args:
        user_id: Unique user identifier
        role: User role (customer, broker)
        
    Returns:
        Encoded JWT token string
    """
    expiry = datetime.now(UTC) + timedelta(hours=JWT_EXPIRY_HOURS)
    
    payload = {
        "sub": user_id,
        "role": role,
        "exp": expiry,
    }
    
    token = jwt.encode(payload, settings.JWT_SECRET, algorithm=JWT_ALGORITHM)
    return token


def decode_access_token(token: str) -> dict[str, str]:
    """Decode and validate a JWT access token.
    
    Args:
        token: JWT token string to decode
        
    Returns:
        Decoded payload containing sub (user_id) and role
        
    Raises:
        HTTPException: 401 if token is invalid or expired
    """
    try:
        payload = jwt.decode(
            token,
            settings.JWT_SECRET,
            algorithms=[JWT_ALGORITHM],
        )
        return payload
    except jwt.ExpiredSignatureError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has expired",
        )
    except jwt.InvalidTokenError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token",
        )


async def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(security)],
    db: Annotated[Session, Depends(get_session)],
) -> dict[str, str]:
    """FastAPI dependency to extract and validate the current user from JWT token.
    
    Usage:
        @app.get("/protected")
        def protected_route(user: dict = Depends(get_current_user)):
            return {"user_id": user["user_id"], "role": user["role"]}
    
    Args:
        credentials: Bearer token from Authorization header
        db: Database session
        
    Returns:
        Dict with user_id, role, and email
        
    Raises:
        HTTPException: 401 if token is invalid or user not found
    """
    token = credentials.credentials
    payload = decode_access_token(token)
    
    user_id = payload.get("sub")
    role = payload.get("role")
    
    if not user_id or not role:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token payload",
        )
    
    # Verify user exists in database
    from sqlalchemy import text
    result = db.execute(
        text("SELECT user_id, email, role FROM users WHERE user_id = :user_id"),
        {"user_id": user_id}
    ).fetchone()
    
    if not result:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found",
        )
    
    return {
        "user_id": result.user_id,
        "email": result.email,
        "role": result.role,
    }


def require_role(required_role: str):
    """Create a dependency that requires a specific user role.
    
    Usage:
        @app.get("/broker-only")
        def broker_route(user: dict = Depends(require_role("broker"))):
            return {"message": "Broker access granted"}
    
    Args:
        required_role: Role required to access the route (e.g., "broker")
        
    Returns:
        FastAPI dependency function
        
    Raises:
        HTTPException: 403 if user does not have required role
    """
    async def role_checker(
        user: Annotated[dict, Depends(get_current_user)]
    ) -> dict:
        if user["role"] != required_role:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied. {required_role} role required",
            )
        return user
    
    return role_checker


def is_broker_request(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(optional_security)],
) -> bool:
    """True when a public route is called with a valid broker token; never raises.

    Used to show broker-only fields (e.g. ``Listing.notes``) on public routes.
    Anonymous, customer and invalid tokens all give False.
    """
    if credentials is None:
        return False
    try:
        payload = decode_access_token(credentials.credentials)
    except HTTPException:
        return False
    return payload.get("role") == "broker"


def public_listing(listing):
    """The listing without internal fields (``notes``: data-team remarks, photo links)."""
    if getattr(listing, "notes", None) is None:
        return listing
    return listing.model_copy(update={"notes": None})
