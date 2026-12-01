"""Tests for conversations API endpoints.

Tests verify:
1. AI stays silent when mode is not AI_ACTIVE
2. Conversation ownership enforcement (customer vs customer vs broker)
3. PII sanitization before sending to agent
4. End-to-end conversation flow
5. Race condition protection (broker takeover during AI processing)

NOTE: These tests require a running test database.
Run migrations first: alembic upgrade head
Set DATABASE_URL environment variable for test database.
"""

import uuid
from datetime import datetime, timezone
from unittest.mock import Mock, patch, MagicMock

import pytest
from fastapi.testclient import TestClient

from app.contracts import Mode
from app.core.auth import create_access_token
from app.main import app
from app.services.interfaces import AgentTurn
from app.services.registry import get_agent

client = TestClient(app, raise_server_exceptions=False)


# ---- Test 3: PII sanitization (unit test - no DB required) ----

class TestPIISanitization:
    """Test that PII sanitization function works correctly."""
    
    def test_email_sanitization(self):
        """Email addresses are removed."""
        from app.api.v1.conversations import sanitize_pii
        
        text = "My email is john@example.com and I need help"
        sanitized = sanitize_pii(text)
        
        assert "john@example.com" not in sanitized
        assert "[REDACTED]" in sanitized
        assert "My email is" in sanitized
        assert "and I need help" in sanitized
    
    def test_egyptian_phone_sanitization(self):
        """Egyptian mobile numbers are removed."""
        from app.api.v1.conversations import sanitize_pii
        
        text = "Call me at 01012345678 or 01112345678"
        sanitized = sanitize_pii(text)
        
        assert "01012345678" not in sanitized
        assert "01112345678" not in sanitized
        assert "[REDACTED]" in sanitized
        assert "Call me at" in sanitized
    
    def test_international_phone_sanitization(self):
        """International format phones are removed."""
        from app.api.v1.conversations import sanitize_pii
        
        # Test with less spacing (more realistic)
        text = "WhatsApp: +201012345678"
        sanitized = sanitize_pii(text)
        
        assert "[REDACTED]" in sanitized
        assert "1012345678" not in sanitized
    
    def test_multiple_pii_types(self):
        """Multiple PII types are all removed."""
        from app.api.v1.conversations import sanitize_pii
        
        text = "Email: test@example.com, Phone: 01012345678"
        sanitized = sanitize_pii(text)
        
        assert "test@example.com" not in sanitized
        assert "01012345678" not in sanitized
        assert sanitized.count("[REDACTED]") == 2


# ---- Integration tests (require database) ----
# Uncomment and run these after setting up test database

"""
# ---- Fixtures ----

@pytest.fixture
def db():
    '''Get database session for test setup.'''
    from app.core.db import get_session
    db_gen = get_session()
    db = next(db_gen)
    try:
        yield db
    finally:
        db.rollback()  # Rollback any changes
        db.close()


@pytest.fixture
def test_customer(db):
    '''Create a test customer user.'''
    from sqlalchemy import text
    from app.core.auth import hash_password
    
    user_id = f"user_{uuid.uuid4().hex[:8]}"
    email = f"customer_{uuid.uuid4().hex[:8]}@example.com"
    
    db.execute(
        text('''
            INSERT INTO users (user_id, email, name, password_hash, role, created_at)
            VALUES (:user_id, :email, :name, :password_hash, 'customer', :created_at)
        '''),
        {
            "user_id": user_id,
            "email": email,
            "name": "Test Customer",
            "password_hash": hash_password("testpass"),
            "created_at": datetime.now(timezone.utc),
        }
    )
    db.commit()
    return {"user_id": user_id, "email": email, "role": "customer"}


@pytest.fixture
def auth_headers_customer(test_customer):
    '''Generate auth headers for test customer.'''
    token = create_access_token(test_customer["user_id"], test_customer["role"])
    return {"Authorization": f"Bearer {token}"}


# ---- Test 1: AI stays silent after takeover ----

class TestAISilentAfterTakeover:
    '''Test that AI does not respond when conversation mode is not AI_ACTIVE.'''
    
    def test_ai_silent_when_mode_human_active(self, db, test_customer, auth_headers_customer):
        '''AI stays silent when conversation is in HUMAN_ACTIVE mode.'''
        from sqlalchemy import text
        
        # 1. Create conversation
        response = client.post("/api/v1/conversations", headers=auth_headers_customer)
        assert response.status_code == 201
        conversation_id = response.json()["conversation_id"]
        
        # 2. Set mode to HUMAN_ACTIVE
        db.execute(
            text('''UPDATE conversations SET mode = :mode WHERE conversation_id = :id'''),
            {"mode": Mode.HUMAN_ACTIVE.value, "id": conversation_id}
        )
        db.commit()
        
        # 3. Mock agent
        mock_agent = Mock()
        app.dependency_overrides[get_agent] = lambda: mock_agent
        
        try:
            # 4. Send message
            response = client.post(
                f"/api/v1/conversations/{conversation_id}/messages",
                headers=auth_headers_customer,
                json={"text": "Hello"}
            )
            
            assert response.status_code == 200
            
            # 5. Agent should NOT be called
            mock_agent.run_turn.assert_not_called()
            
            # 6. No new AI message
            messages = response.json()["messages"]
            ai_messages = [m for m in messages if m["role"] == "ai"]
            assert len(ai_messages) == 1  # Only greeting
        finally:
            app.dependency_overrides.clear()


# ---- Test 2: Conversation ownership ----

@pytest.fixture
def test_customer_b(db):
    '''Create second customer.'''
    from sqlalchemy import text
    from app.core.auth import hash_password
    
    user_id = f"user_{uuid.uuid4().hex[:8]}"
    email = f"customerb_{uuid.uuid4().hex[:8]}@example.com"
    
    db.execute(
        text('''
            INSERT INTO users (user_id, email, name, password_hash, role, created_at)
            VALUES (:user_id, :email, :name, :password_hash, 'customer', :created_at)
        '''),
        {
            "user_id": user_id,
            "email": email,
            "name": "Customer B",
            "password_hash": hash_password("testpass"),
            "created_at": datetime.now(timezone.utc),
        }
    )
    db.commit()
    return {"user_id": user_id, "email": email, "role": "customer"}


@pytest.fixture
def auth_headers_customer_b(test_customer_b):
    token = create_access_token(test_customer_b["user_id"], test_customer_b["role"])
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def test_broker(db):
    '''Create broker.'''
    from sqlalchemy import text
    from app.core.auth import hash_password
    
    user_id = f"broker_{uuid.uuid4().hex[:8]}"
    email = f"broker_{uuid.uuid4().hex[:8]}@example.com"
    
    db.execute(
        text('''
            INSERT INTO users (user_id, email, name, password_hash, role, created_at)
            VALUES (:user_id, :email, :name, :password_hash, 'broker', :created_at)
        '''),
        {
            "user_id": user_id,
            "email": email,
            "name": "Broker",
            "password_hash": hash_password("testpass"),
            "created_at": datetime.now(timezone.utc),
        }
    )
    db.commit()
    return {"user_id": user_id, "email": email, "role": "broker"}


@pytest.fixture
def auth_headers_broker(test_broker):
    token = create_access_token(test_broker["user_id"], test_broker["role"])
    return {"Authorization": f"Bearer {token}"}


class TestConversationOwnership:
    '''Test conversation ownership.'''
    
    def test_customer_cannot_read_other_conversation(
        self, test_customer, test_customer_b, auth_headers_customer, auth_headers_customer_b
    ):
        # Customer A creates conversation
        response = client.post("/api/v1/conversations", headers=auth_headers_customer)
        conversation_id = response.json()["conversation_id"]
        
        # Customer A can read
        response = client.get(f"/api/v1/conversations/{conversation_id}", headers=auth_headers_customer)
        assert response.status_code == 200
        
        # Customer B cannot read
        response = client.get(f"/api/v1/conversations/{conversation_id}", headers=auth_headers_customer_b)
        assert response.status_code == 403
    
    def test_broker_can_read_any_conversation(
        self, test_customer, test_broker, auth_headers_customer, auth_headers_broker
    ):
        # Customer creates
        response = client.post("/api/v1/conversations", headers=auth_headers_customer)
        conversation_id = response.json()["conversation_id"]
        
        # Broker can read
        response = client.get(f"/api/v1/conversations/{conversation_id}", headers=auth_headers_broker)
        assert response.status_code == 200


# ---- Test 4: End-to-end ----

class TestEndToEnd:
    '''Test complete conversation flow.'''
    
    def test_create_and_send_message(self, test_customer, auth_headers_customer):
        # Mock agent
        mock_agent = Mock()
        
        def mock_run_turn(conv_id, text):
            turn = AgentTurn()
            turn.reply_text = "Response from AI"
            turn.card_listing_ids = []
            turn.mode = Mode.AI_ACTIVE
            from app.contracts import LeadState
            turn.lead_state = LeadState(
                conversation_id=conv_id,
                lead_id=f"lead_{conv_id}",
                mode=Mode.AI_ACTIVE
            )
            return turn
        
        mock_agent.run_turn = Mock(side_effect=mock_run_turn)
        app.dependency_overrides[get_agent] = lambda: mock_agent
        
        try:
            # Create
            response = client.post("/api/v1/conversations", headers=auth_headers_customer)
            assert response.status_code == 201
            conversation_id = response.json()["conversation_id"]
            
            # Verify greeting
            assert len(response.json()["messages"]) == 1
            assert response.json()["messages"][0]["role"] == "ai"
            
            # Send message
            response = client.post(
                f"/api/v1/conversations/{conversation_id}/messages",
                headers=auth_headers_customer,
                json={"text": "Hello"}
            )
            
            assert response.status_code == 200
            messages = response.json()["messages"]
            
            # Greeting + user + AI reply
            assert len(messages) == 3
            assert messages[1]["role"] == "user"
            assert messages[2]["role"] == "ai"
            assert messages[2]["text"] == "Response from AI"
            
        finally:
            app.dependency_overrides.clear()


# ---- Test 5: Race condition ----

class TestRaceCondition:
    '''Test broker takeover protection.'''
    
    def test_ai_response_dropped_on_takeover(self, db, test_customer, auth_headers_customer):
        from sqlalchemy import text
        
        # Create conversation
        response = client.post("/api/v1/conversations", headers=auth_headers_customer)
        conversation_id = response.json()["conversation_id"]
        
        # Mock agent that triggers takeover during processing
        mock_agent = Mock()
        
        def takeover_during_processing(conv_id, text):
            # Simulate broker takeover
            db.execute(
                text('''UPDATE conversations SET mode = :mode, version = version + 1 WHERE conversation_id = :id'''),
                {"mode": Mode.HUMAN_ACTIVE.value, "id": conv_id}
            )
            db.commit()
            
            # Agent still returns response
            turn = AgentTurn()
            turn.reply_text = "Should be dropped"
            turn.card_listing_ids = []
            turn.mode = Mode.AI_ACTIVE
            from app.contracts import LeadState
            turn.lead_state = LeadState(conversation_id=conv_id, lead_id="test", mode=Mode.AI_ACTIVE)
            return turn
        
        mock_agent.run_turn = Mock(side_effect=takeover_during_processing)
        app.dependency_overrides[get_agent] = lambda: mock_agent
        
        try:
            response = client.post(
                f"/api/v1/conversations/{conversation_id}/messages",
                headers=auth_headers_customer,
                json={"text": "Test"}
            )
            
            # Agent called
            mock_agent.run_turn.assert_called_once()
            
            # AI response NOT stored
            messages = response.json()["messages"]
            ai_messages = [m for m in messages if m["role"] == "ai"]
            assert len(ai_messages) == 1  # Only greeting
            
            # Mode changed
            assert response.json()["mode"] == Mode.HUMAN_ACTIVE.value
            
        finally:
            app.dependency_overrides.clear()
"""
