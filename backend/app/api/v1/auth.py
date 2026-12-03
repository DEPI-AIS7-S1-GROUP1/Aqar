"""Authentication API endpoints.

Provides signup, login, and user profile endpoints with JWT authentication.
Includes rate limiting on login to prevent brute force attacks.
"""

import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, EmailStr, Field, ConfigDict
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.auth import create_access_token, get_current_user, hash_password, verify_password
from app.core.db import get_session

logger = logging.getLogger(__name__)

router = APIRouter()

# Rate limiting configuration
_rate_limit_store: dict[str, list[datetime]] = {}
RATE_LIMIT_ATTEMPTS = 5
RATE_LIMIT_WINDOW_SECONDS = 60


def check_rate_limit(request: Request) -> None:
    """Enforce rate limiting on login attempts."""
    client_ip = request.client.host if request.client else "unknown"
    now = datetime.now(timezone.utc)
    
    # Clean expired entries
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
    
    # Record attempt
    if client_ip not in _rate_limit_store:
        _rate_limit_store[client_ip] = []
    _rate_limit_store[client_ip].append(now)


# Request/Response models

class SignupRequest(BaseModel):
    """User registration request."""
    
    email: EmailStr = Field(..., description="User email address", examples=["user@example.com"])
    password: str = Field(..., min_length=8, description="Password (min 8 characters)", examples=["SecurePass123"])
    name: str = Field(..., min_length=1, max_length=100, description="Full name", examples=["John Smith"])
    role: str = Field(..., pattern="^(customer|broker)$", description="User role", examples=["customer"])
    
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [{
                "email": "john.smith@example.com",
                "password": "SecurePass123",
                "name": "John Smith",
                "role": "customer"
            }]
        }
    )


class LoginRequest(BaseModel):
    """User login request."""
    
    email: EmailStr = Field(..., description="Registered email", examples=["broker1@aqar.com"])
    password: str = Field(..., description="Account password", examples=["broker1pass"])
    
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [{
                "email": "broker1@aqar.com",
                "password": "broker1pass"
            }]
        }
    )


class TokenResponse(BaseModel):
    """JWT authentication token."""
    
    access_token: str = Field(..., description="JWT access token (valid 24 hours)")
    token_type: str = Field(default="bearer", description="Token type")
    
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [{
                "access_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...",
                "token_type": "bearer"
            }]
        }
    )


class UserResponse(BaseModel):
    """User profile information."""
    
    user_id: str = Field(..., description="Unique user identifier")
    email: str = Field(..., description="User email address")
    name: str = Field(..., description="Full name")
    role: str = Field(..., description="User role (customer or broker)")
    is_new: bool = Field(..., description="True if user has no conversation history")
    created_at: datetime = Field(..., description="Account creation timestamp")
    
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [{
                "user_id": "550e8400-e29b-41d4-a716-446655440000",
                "email": "john.smith@example.com",
                "name": "John Smith",
                "role": "customer",
                "is_new": True,
                "created_at": "2024-01-15T10:30:00Z"
            }]
        }
    )


# Endpoints

@router.post(
    "/signup",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register new user",
    description="Create a new user account. Passwords are hashed with bcrypt. Returns JWT token for immediate authentication.",
    responses={
        201: {"description": "Account created successfully"},
        409: {"description": "Email already registered"},
        422: {"description": "Validation error"}
    },
    tags=["auth"],
)
def signup(
    data: SignupRequest,
    db: Annotated[Session, Depends(get_session)],
) -> TokenResponse:
    """Register a new user account."""
    logger.info(f"Signup attempt for email: {data.email}")
    # Check email uniqueness
    existing = db.execute(
        text("SELECT user_id FROM users WHERE email = :email"),
        {"email": data.email}
    ).fetchone()
    
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email already registered",
        )
    
    # Create user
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
    
    logger.info(f"User created: {user_id}")
    
    token = create_access_token(user_id=user_id, role=data.role)
    return TokenResponse(access_token=token)


@router.post(
    "/login",
    response_model=TokenResponse,
    summary="User login",
    description="Authenticate with email and password. Rate limited to 5 attempts per minute per IP. Returns JWT token valid for 24 hours.",
    responses={
        200: {"description": "Login successful"},
        401: {"description": "Invalid credentials"},
        429: {"description": "Rate limit exceeded"}
    },
    tags=["auth"],
)
def login(
    data: LoginRequest,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
) -> TokenResponse:
    """Authenticate user and return JWT token."""
    check_rate_limit(request)
    
    # Fetch user
    result = db.execute(
        text("SELECT user_id, password_hash, role FROM users WHERE email = :email"),
        {"email": data.email}
    ).fetchone()
    
    # Uniform error message for security
    if not result or not verify_password(data.password, result.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )
    
    token = create_access_token(user_id=result.user_id, role=result.role)
    return TokenResponse(access_token=token)


@router.get(
    "/me",
    response_model=UserResponse,
    summary="Get current user",
    description="Retrieve authenticated user profile. Requires valid JWT token in Authorization header.",
    responses={
        200: {"description": "User profile retrieved"},
        401: {"description": "Not authenticated or invalid token"}
    },
    tags=["auth"],
)
def get_me(
    user: Annotated[dict, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_session)],
) -> UserResponse:
    """Get authenticated user profile."""
    result = db.execute(
        text("SELECT user_id, email, name, role, created_at FROM users WHERE user_id = :user_id"),
        {"user_id": user["user_id"]}
    ).fetchone()
    
    if not result:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )
    
    # Check conversation history
    conversation_count = db.execute(
        text("SELECT COUNT(*) as count FROM conversations WHERE user_id = :user_id"),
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
