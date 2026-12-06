"""Tests for authentication endpoints and authorization.

Covers signup, login, token validation, and role-based access control.
"""

import os
import uuid
from datetime import UTC, datetime
from typing import Annotated

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.v1.auth import router as auth_router
from app.core.auth import create_access_token, hash_password, require_role
from app.core.errors import register_exception_handlers


@pytest.fixture
def app() -> FastAPI:
    """Create test FastAPI app with auth router."""
    test_app = FastAPI()
    register_exception_handlers(test_app)
    test_app.include_router(auth_router, prefix="/auth")
    
    # Add a broker-only test route
    @test_app.get("/broker-only")
    def broker_only_route(user: Annotated[dict, Depends(require_role("broker"))]):
        return {"message": "Broker access granted", "user_id": user["user_id"]}
    
    return test_app


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    """Create test client."""
    return TestClient(app)


@pytest.fixture
def db_session() -> Session:
    """Create test database session."""
    if not os.getenv("DATABASE_URL"):
        pytest.skip("needs DATABASE_URL (a Postgres migrated with alembic upgrade head)")
    from app.core.db import SessionLocal
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def clean_test_users(db_session: Session):
    """Clean up test users before and after test."""
    test_emails = [
        "test@example.com",
        "duplicate@example.com",
        "broker@test.com",
        "customer@test.com",
    ]
    
    # Clean before
    for email in test_emails:
        db_session.execute(
            text("DELETE FROM users WHERE email = :email"),
            {"email": email}
        )
    db_session.commit()
    
    yield
    
    # Clean after
    for email in test_emails:
        db_session.execute(
            text("DELETE FROM users WHERE email = :email"),
            {"email": email}
        )
    db_session.commit()


def test_signup_success(client: TestClient, clean_test_users):
    """Test successful user signup returns 201 with JWT token."""
    response = client.post(
        "/auth/signup",
        json={
            "email": "test@example.com",
            "password": "securepass123",
            "name": "Test User",
            "role": "customer",
        }
    )
    
    assert response.status_code == 201
    data = response.json()
    assert "access_token" in data
    assert data["token_type"] == "bearer"
    assert len(data["access_token"]) > 0
    # Same fields as GET /auth/me (frontend AuthResponse): user + is_new.
    user = data["user"]
    assert set(user) == {"user_id", "email", "name", "role", "created_at"}
    assert user["email"] == "test@example.com"
    assert user["name"] == "Test User"
    assert user["role"] == "customer"
    assert data["is_new"] is True


def test_signup_without_role_creates_customer(client: TestClient, clean_test_users):
    """The frontend signup form sends no role."""
    response = client.post(
        "/auth/signup",
        json={"email": "customer@test.com", "password": "securepass123", "name": "No Role",
              "phone": None, "contact_consent": False},
    )
    assert response.status_code == 201, response.text
    assert response.json()["user"]["role"] == "customer"


def test_signup_as_broker_still_creates_customer(
    client: TestClient, db_session: Session, clean_test_users
):
    """Public signup must not hand out broker accounts (they can read every lead)."""
    response = client.post(
        "/auth/signup",
        json={"email": "broker@test.com", "password": "securepass123", "name": "Sneaky",
              "role": "broker"},
    )
    assert response.status_code == 201, response.text
    assert response.json()["user"]["role"] == "customer"
    stored = db_session.execute(
        text("SELECT role FROM users WHERE email = 'broker@test.com'")
    ).scalar_one()
    assert stored == "customer"
    # The token is a customer token too: broker routes refuse it.
    me = client.get("/auth/me",
                    headers={"Authorization": f"Bearer {response.json()['access_token']}"})
    assert me.json()["role"] == "customer"


def test_signup_duplicate_email_returns_409(client: TestClient, clean_test_users):
    """Test signup with existing email returns 409 conflict."""
    # First signup
    client.post(
        "/auth/signup",
        json={
            "email": "duplicate@example.com",
            "password": "password123",
            "name": "First User",
            "role": "customer",
        }
    )
    
    # Duplicate signup
    response = client.post(
        "/auth/signup",
        json={
            "email": "duplicate@example.com",
            "password": "different456",
            "name": "Second User",
            "role": "customer",
        }
    )
    
    assert response.status_code == 409
    data = response.json()
    assert "error" in data
    assert data["error"]["code"] == "conflict"
    assert "already registered" in data["error"]["message"].lower()


def test_login_success(client: TestClient, db_session: Session, clean_test_users):
    """Test successful login returns JWT token."""
    # Create user manually
    user_id = str(uuid.uuid4())
    password_hash = hash_password("mypassword")
    
    db_session.execute(
        text("""
            INSERT INTO users (user_id, email, name, password_hash, role, created_at)
            VALUES (:user_id, :email, :name, :password_hash, :role, :created_at)
        """),
        {
            "user_id": user_id,
            "email": "test@example.com",
            "name": "Test User",
            "password_hash": password_hash,
            "role": "customer",
            "created_at": datetime.now(UTC),
        }
    )
    db_session.commit()
    
    # Login
    response = client.post(
        "/auth/login",
        json={
            "email": "test@example.com",
            "password": "mypassword",
        }
    )
    
    assert response.status_code == 200
    data = response.json()
    assert "access_token" in data
    assert data["token_type"] == "bearer"
    assert data["user"]["user_id"] == user_id
    assert data["user"]["name"] == "Test User"
    assert data["user"]["role"] == "customer"
    assert data["is_new"] is True


def test_login_wrong_password_returns_401(client: TestClient, db_session: Session, clean_test_users):
    """Test login with wrong password returns 401 with generic message."""
    # Create user
    user_id = str(uuid.uuid4())
    password_hash = hash_password("correctpass")
    
    db_session.execute(
        text("""
            INSERT INTO users (user_id, email, name, password_hash, role, created_at)
            VALUES (:user_id, :email, :name, :password_hash, :role, :created_at)
        """),
        {
            "user_id": user_id,
            "email": "test@example.com",
            "name": "Test User",
            "password_hash": password_hash,
            "role": "customer",
            "created_at": datetime.now(UTC),
        }
    )
    db_session.commit()
    
    # Login with wrong password
    response = client.post(
        "/auth/login",
        json={
            "email": "test@example.com",
            "password": "wrongpass",
        }
    )
    
    assert response.status_code == 401
    data = response.json()
    assert "error" in data
    assert data["error"]["code"] == "unauthorized"
    # Same message for security (don't reveal if email exists)
    assert "invalid" in data["error"]["message"].lower()


def test_login_unknown_email_returns_401(client: TestClient, clean_test_users):
    """Test login with unknown email returns 401 with same message as wrong password."""
    response = client.post(
        "/auth/login",
        json={
            "email": "unknown@example.com",
            "password": "anypassword",
        }
    )
    
    assert response.status_code == 401
    data = response.json()
    assert "error" in data
    assert "invalid" in data["error"]["message"].lower()


def test_broker_only_route_allows_broker(app: FastAPI, db_session: Session, clean_test_users):
    """Test broker-only route allows access for broker role."""
    # Create broker user
    broker_id = str(uuid.uuid4())
    password_hash = hash_password("brokerpass")
    
    db_session.execute(
        text("""
            INSERT INTO users (user_id, email, name, password_hash, role, created_at)
            VALUES (:user_id, :email, :name, :password_hash, :role, :created_at)
        """),
        {
            "user_id": broker_id,
            "email": "broker@test.com",
            "name": "Broker User",
            "password_hash": password_hash,
            "role": "broker",
            "created_at": datetime.now(UTC),
        }
    )
    db_session.commit()
    
    # Create token
    token = create_access_token(user_id=broker_id, role="broker")
    
    # Access broker-only route
    client = TestClient(app)
    response = client.get(
        "/broker-only",
        headers={"Authorization": f"Bearer {token}"}
    )
    
    assert response.status_code == 200
    data = response.json()
    assert data["message"] == "Broker access granted"
    assert data["user_id"] == broker_id


def test_broker_only_route_returns_403_for_customer(app: FastAPI, db_session: Session, clean_test_users):
    """Test broker-only route returns 403 for customer role."""
    # Create customer user
    customer_id = str(uuid.uuid4())
    password_hash = hash_password("customerpass")
    
    db_session.execute(
        text("""
            INSERT INTO users (user_id, email, name, password_hash, role, created_at)
            VALUES (:user_id, :email, :name, :password_hash, :role, :created_at)
        """),
        {
            "user_id": customer_id,
            "email": "customer@test.com",
            "name": "Customer User",
            "password_hash": password_hash,
            "role": "customer",
            "created_at": datetime.now(UTC),
        }
    )
    db_session.commit()
    
    # Create token with customer role
    token = create_access_token(user_id=customer_id, role="customer")
    
    # Try to access broker-only route
    client = TestClient(app)
    response = client.get(
        "/broker-only",
        headers={"Authorization": f"Bearer {token}"}
    )
    
    assert response.status_code == 403
    data = response.json()
    assert "error" in data
    assert data["error"]["code"] == "forbidden"
    assert "broker" in data["error"]["message"].lower()


def test_rate_limiting_on_login(client: TestClient, clean_test_users):
    """Test login endpoint rate limiting returns 429 after 5 attempts."""
    # Make 5 failed login attempts
    for _ in range(5):
        client.post(
            "/auth/login",
            json={
                "email": "test@example.com",
                "password": "wrongpass",
            }
        )
    
    # 6th attempt should be rate limited
    response = client.post(
        "/auth/login",
        json={
            "email": "test@example.com",
            "password": "wrongpass",
        }
    )
    
    assert response.status_code == 429
    data = response.json()
    assert "error" in data
    assert data["error"]["code"] == "too_many_requests"


def test_get_me_returns_user_profile(client: TestClient, db_session: Session, clean_test_users):
    """Test /auth/me returns current user profile with is_new field."""
    # Create user
    user_id = str(uuid.uuid4())
    password_hash = hash_password("testpass")
    
    db_session.execute(
        text("""
            INSERT INTO users (user_id, email, name, password_hash, role, created_at)
            VALUES (:user_id, :email, :name, :password_hash, :role, :created_at)
        """),
        {
            "user_id": user_id,
            "email": "test@example.com",
            "name": "Test User",
            "password_hash": password_hash,
            "role": "customer",
            "created_at": datetime.now(UTC),
        }
    )
    db_session.commit()
    
    # Create token
    token = create_access_token(user_id=user_id, role="customer")
    
    # Get profile
    response = client.get(
        "/auth/me",
        headers={"Authorization": f"Bearer {token}"}
    )
    
    assert response.status_code == 200
    data = response.json()
    assert data["user_id"] == user_id
    assert data["email"] == "test@example.com"
    assert data["name"] == "Test User"
    assert data["role"] == "customer"
    assert data["is_new"] is True  # No conversations yet


def test_get_me_is_new_false_with_conversation(client: TestClient, db_session: Session, clean_test_users):
    """Test is_new field is false when user has conversations."""
    # Create user
    user_id = str(uuid.uuid4())
    password_hash = hash_password("testpass")
    
    db_session.execute(
        text("""
            INSERT INTO users (user_id, email, name, password_hash, role, created_at)
            VALUES (:user_id, :email, :name, :password_hash, :role, :created_at)
        """),
        {
            "user_id": user_id,
            "email": "test@example.com",
            "name": "Test User",
            "password_hash": password_hash,
            "role": "customer",
            "created_at": datetime.now(UTC),
        }
    )
    
    # Create a conversation for this user
    conv_id = str(uuid.uuid4())
    db_session.execute(
        text("""
            INSERT INTO conversations (conversation_id, user_id, mode, created_at, updated_at)
            VALUES (:conversation_id, :user_id, :mode, :created_at, :updated_at)
        """),
        {
            "conversation_id": conv_id,
            "user_id": user_id,
            "mode": "AI_ACTIVE",
            "created_at": datetime.now(UTC),
            "updated_at": datetime.now(UTC),
        }
    )
    db_session.commit()
    
    # Create token
    token = create_access_token(user_id=user_id, role="customer")
    
    # Get profile
    response = client.get(
        "/auth/me",
        headers={"Authorization": f"Bearer {token}"}
    )
    
    assert response.status_code == 200
    data = response.json()
    assert data["is_new"] is False  # Has conversations


# ------------------------------------------------------------- phone and consent (round 3)

def _contact(db_session: Session, email: str):
    return db_session.execute(
        text("SELECT uc.phone, uc.contact_consent, uc.consent_at FROM users u "
             "LEFT JOIN user_contacts uc ON uc.user_id = u.user_id WHERE u.email = :e"),
        {"e": email}).fetchone()


def test_signup_saves_phone_and_consent_in_user_contacts(
    client: TestClient, db_session: Session, clean_test_users
):
    response = client.post(
        "/auth/signup",
        json={"email": "customer@test.com", "password": "securepass123", "name": "With Phone",
              "phone": " 01012345678 ", "contact_consent": True},
    )
    assert response.status_code == 201, response.text
    assert "phone" not in response.json()["user"]  # never echoed back
    row = _contact(db_session, "customer@test.com")
    assert row.phone == "01012345678" and row.contact_consent is True
    assert row.consent_at is not None


def test_signup_without_phone_or_consent_stores_no_contact(
    client: TestClient, db_session: Session, clean_test_users
):
    response = client.post(
        "/auth/signup",
        json={"email": "customer@test.com", "password": "securepass123", "name": "No Phone",
              "phone": "", "contact_consent": False},
    )
    assert response.status_code == 201, response.text
    assert _contact(db_session, "customer@test.com").phone is None


def test_signup_rejects_a_phone_that_is_not_a_number(client: TestClient):
    response = client.post(
        "/auth/signup",
        json={"email": "customer@test.com", "password": "securepass123", "name": "Bad",
              "phone": "call me maybe", "contact_consent": True},
    )
    assert response.status_code == 422


def test_signup_and_login_against_postgres_log_no_email(
    client: TestClient, clean_test_users, caplog
):
    """Same check as tests/test_log_privacy.py, with the real database."""
    import logging

    from app.api.v1.auth import _rate_limit_store
    from app.core.privacy import install_log_redaction

    install_log_redaction()  # app.main does this at startup; this test app has no main
    _rate_limit_store.clear()
    caplog.set_level(logging.DEBUG)
    body = {"email": "customer@test.com", "password": "securepass123", "name": "Log Check",
            "phone": "01098765432", "contact_consent": True}
    assert client.post("/auth/signup", json=body).status_code == 201
    assert client.post("/auth/signup", json=body).status_code == 409
    assert client.post("/auth/login", json={"email": body["email"],
                                            "password": body["password"]}).status_code == 200

    logged = "\n".join(f"{r.getMessage()} {r.exc_text or ''} {vars(r)}" for r in caplog.records)
    for secret in ("customer@test.com", "01098765432", "securepass123", "Log Check"):
        assert secret not in logged
