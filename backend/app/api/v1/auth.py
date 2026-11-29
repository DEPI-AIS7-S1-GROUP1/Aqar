"""Authentication API endpoints.

Provides signup, login, and user profile endpoints with JWT authentication.
Includes rate limiting on login to prevent brute force attacks.
"""

import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.auth import create_access_token, get_current_user, hash_password, verify_password
from app.core.db import get_session

logger = logging.getLogger(__name__)

router = APIRouter()

# In-memory rate limiting (5 attempts per IP per minute)
# Format: {ip: [(timestamp1, timestamp2, ...)]}
_rate_limit_store: dict[str, list[datetime]] = {}
RATE_LIMIT_ATTEMPTS = 5
RATE_LIMIT_WINDOW_SECONDS = 60


def check_rate_limit(request: Request) -> None:
    """Check if request IP has exceeded rate limit.
    
    Args:
        request: FastAPI request containing client IP
        
    Raises:
        HTTPException: 429 if rate limit exceeded
    """
    client_ip = request.client.host if request.client else "unknown"
    now = datetime.now(timezone.utc)
    
    # Clean up old entries
    if client_ip in _rate_limit_store:
        cutoff = now - timedelta(seconds=RATE_LIMIT_WINDOW_SECONDS)
        _rate_limit_store[client_ip] = [
            ts for ts in _rate_limit_store[client_ip] if ts > cutoff
        ]
    
    # Check limit
    attempts = _rate_limit_store.get(client_ip, [])
    if len(attempts) >= RATE_LIMIT_ATTEMPTS:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many login attempts. Please try again later",
        )
    
    # Record this attempt
    if client_ip not in _rate_limit_store:
        _rate_limit_store[client_ip] = []
    _rate_limit_store[client_ip].append(now)


# Request/Response models

class SignupRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8)
    name: str = Field(min_length=1)
    role: str = Field(pattern="^(customer|broker)$")


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class UserResponse(BaseModel):
    user_id: str
    email: str
    name: str
    role: str
    is_new: bool
    created_at: datetime


# Endpoints

@router.post(
    "/signup",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["auth"],
    summary="Create a new user account",
)
def signup(
    data: SignupRequest,
    db: Annotated[Session, Depends(get_session)],
) -> TokenResponse:
    """Create a new user account and return JWT access token.
    
    Returns 409 if email already exists.
    Password is hashed with bcrypt before storage.
    """
    # Check if email already exists
    existing = db.execute(
        text("SELECT user_id FROM users WHERE email = :email"),
        {"email": data.email}
    ).fetchone()
    
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email already registered",
        )
    
    # Create new user
    user_id = str(uuid.uuid4())
    password_hash = hash_password(data.password)
    
    db.execute(
        text("""
            INSERT INTO users (user_id, email, name, password_hash, role, created_at)
            VALUES (:user_id, :email, :name, :password_hash, :role, :created_at)
        """),
        {
            "user_id": user_id,
            "email": data.email,
            "name": data.name,
            "password_hash": password_hash,
            "role": data.role,
            "created_at": datetime.now(timezone.utc),
        }
    )
    db.commit()
    
    logger.info(f"New user created: {user_id} ({data.email})")
    
    # Generate JWT token
    token = create_access_token(user_id=user_id, role=data.role)
    
    return TokenResponse(access_token=token)


@router.post(
    "/login",
    response_model=TokenResponse,
    tags=["auth"],
    summary="Login with email and password",
)
def login(
    data: LoginRequest,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
) -> TokenResponse:
    """Login with email and password.
    
    Returns JWT access token on success.
    Returns 401 for invalid credentials (same message for wrong email or password).
    Rate limited to 5 attempts per minute per IP.
    """
    # Check rate limit
    check_rate_limit(request)
    
    # Fetch user
    result = db.execute(
        text("""
            SELECT user_id, password_hash, role
            FROM users
            WHERE email = :email
        """),
        {"email": data.email}
    ).fetchone()
    
    # Same error message for wrong email or wrong password (security best practice)
    if not result or not verify_password(data.password, result.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )
    
    # Generate JWT token
    token = create_access_token(user_id=result.user_id, role=result.role)
    
    return TokenResponse(access_token=token)


@router.get(
    "/me",
    response_model=UserResponse,
    tags=["auth"],
    summary="Get current user profile",
)
def get_me(
    user: Annotated[dict, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_session)],
) -> UserResponse:
    """Get current authenticated user's profile.
    
    Requires valid JWT token in Authorization header.
    is_new field is true if user has no conversations yet.
    """
    # Fetch full user details
    result = db.execute(
        text("""
            SELECT user_id, email, name, role, created_at
            FROM users
            WHERE user_id = :user_id
        """),
        {"user_id": user["user_id"]}
    ).fetchone()
    
    if not result:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )
    
    # Check if user has any conversations
    conversation_count = db.execute(
        text("""
            SELECT COUNT(*) as count
            FROM conversations
            WHERE user_id = :user_id
        """),
        {"user_id": user["user_id"]}
    ).fetchone()
    
    is_new = conversation_count.count == 0
    
    return UserResponse(
        user_id=result.user_id,
        email=result.email,
        name=result.name,
        role=result.role,
        is_new=is_new,
        created_at=result.created_at,
    )
