"""Authentication API endpoints.

Provides signup, login, and user profile endpoints with JWT authentication.
Includes rate limiting on login to prevent brute force attacks.
"""

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.auth import (
    create_access_token,
    get_current_user,
    hash_password,
    verify_password,
)
from app.core.db import get_session
from app.core.privacy import mask_email

logger = logging.getLogger(__name__)

router = APIRouter()

# Rate limiting configuration
_rate_limit_store: dict[str, list[datetime]] = {}
RATE_LIMIT_ATTEMPTS = 5
RATE_LIMIT_WINDOW_SECONDS = 60


def check_rate_limit(request: Request) -> None:
    """Enforce rate limiting on login attempts."""
    client_ip = request.client.host if request.client else "unknown"
    now = datetime.now(UTC)
    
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
    # Public signup always creates a customer. Brokers are created only by
    # scripts/seed_users.py, so a "role" sent here is accepted and ignored.
    role: str | None = Field(
        default=None,
        description="Ignored. Public signup always creates a customer account.",
    )
    # Saved in user_contacts (never in users, never sent to the LLM). Brokers see the
    # phone only when contact_consent is true.
    phone: str | None = Field(
        default=None,
        max_length=20,
        pattern=r"^\+?[0-9][0-9 ()-]{6,18}[0-9]$",
        description="Optional mobile number, shown to brokers only with contact_consent.",
    )
    contact_consent: bool = Field(
        default=False,
        description="The customer agrees that a broker may call them on this phone.",
    )

    @field_validator("phone", mode="before")
    @classmethod
    def _blank_phone_is_none(cls, value):
        if isinstance(value, str):
            value = value.strip()
            return value or None
        return value

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [{
                "email": "john.smith@example.com",
                "password": "SecurePass123",
                "name": "John Smith",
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


class AuthUser(BaseModel):
    """The signed-in user (frontend/lib/types.ts ``User``)."""

    user_id: str
    email: str
    name: str
    role: str = Field(..., description="customer or broker")
    created_at: datetime


class AuthResponse(BaseModel):
    """Login/signup result (frontend/lib/types.ts ``AuthResponse``)."""
    
    access_token: str = Field(..., description="JWT access token (valid 24 hours)")
    token_type: str = Field(default="bearer", description="Token type")
    user: AuthUser
    is_new: bool = Field(..., description="True if the user has no conversation yet")
    
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [{
                "access_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...",
                "token_type": "bearer",
                "user": {
                    "user_id": "550e8400-e29b-41d4-a716-446655440000",
                    "email": "john.smith@example.com",
                    "name": "John Smith",
                    "role": "customer",
                    "created_at": "2024-01-15T10:30:00Z",
                },
                "is_new": True,
            }]
        }
    )


# Kept for imports written before the user/is_new fields were added.
TokenResponse = AuthResponse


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


def _load_user(db: Session, user_id: str):
    return db.execute(
        text("SELECT user_id, email, name, role, created_at FROM users WHERE user_id = :user_id"),
        {"user_id": user_id},
    ).fetchone()


def _is_new(db: Session, user_id: str) -> bool:
    row = db.execute(
        text("SELECT COUNT(*) AS count FROM conversations WHERE user_id = :user_id"),
        {"user_id": user_id},
    ).fetchone()
    return row.count == 0


def _auth_response(db: Session, user_id: str) -> AuthResponse:
    """Token plus the same user fields and is_new that GET /auth/me returns."""
    row = _load_user(db, user_id)
    return AuthResponse(
        access_token=create_access_token(user_id=row.user_id, role=row.role),
        user=AuthUser(user_id=row.user_id, email=row.email, name=row.name,
                      role=row.role, created_at=row.created_at),
        is_new=_is_new(db, row.user_id),
    )


# Endpoints

@router.post(
    "/signup",
    response_model=AuthResponse,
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
) -> AuthResponse:
    """Register a new user account."""
    # Never the email itself: masked (m**@gmail.com). The user_id is logged once created.
    logger.info("Signup attempt for %s", mask_email(data.email))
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
            "role": "customer",  # never data.role: no self-service broker accounts
            "created_at": datetime.now(UTC),
        }
    )
    if data.phone is not None or data.contact_consent:
        # Same transaction as the user row. The phone is not logged.
        db.execute(
            text("""
                INSERT INTO user_contacts (user_id, phone, contact_consent, consent_at)
                VALUES (:user_id, :phone, :consent, :consent_at)
            """),
            {
                "user_id": user_id,
                "phone": data.phone,
                "consent": data.contact_consent,
                "consent_at": datetime.now(UTC) if data.contact_consent else None,
            }
        )
    db.commit()
    
    logger.info(f"User created: {user_id}")
    
    return _auth_response(db, user_id)


@router.post(
    "/login",
    response_model=AuthResponse,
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
) -> AuthResponse:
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
    
    return _auth_response(db, result.user_id)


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
    result = _load_user(db, user["user_id"])
    
    if not result:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )
    
    is_new = _is_new(db, user["user_id"])
    
    return UserResponse(
        user_id=result.user_id,
        email=result.email,
        name=result.name,
        role=result.role,
        is_new=is_new,
        created_at=result.created_at,
    )
