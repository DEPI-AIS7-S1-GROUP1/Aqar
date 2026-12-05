"""Conversations API endpoints.

Provides conversation management and chat messaging with AI.
Implements S2-M2-05 task requirements.
"""

import logging
import re
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.contracts import ChatMessage, Mode, SourceRef, UnitCard
from app.core.auth import get_current_user, require_role
from app.core.db import get_session
from app.services.conversation_store import (
    RealConversationStore,
    get_conversation_store,
)
from app.services.interfaces import Agent, Finance, ListingRepo
from app.services.registry import get_agent, get_finance, get_listing_repo

logger = logging.getLogger(__name__)

router = APIRouter()


# ---- PII Sanitization ----

def sanitize_pii(text: str) -> str:
    """Remove personally identifiable information from text before sending to AI.
    
    Removes and replaces with [REDACTED]:
    - Email addresses
    - Egyptian mobile numbers (010/011/012/015 + 8 digits)
    - International format (+20 10/11/12/15 + 8 digits)
    
    Args:
        text: Original user message text
        
    Returns:
        Sanitized text with PII replaced by [REDACTED]
    """
    # Email addresses
    text = re.sub(
        r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b',
        '[REDACTED]',
        text
    )
    
    # Egyptian mobile numbers: 010/011/012/015 followed by 8 digits
    # Handles with or without spaces/dashes between digits
    text = re.sub(
        r'\b(010|011|012|015)[\s\-]?\d[\s\-]?\d[\s\-]?\d[\s\-]?\d[\s\-]?\d[\s\-]?\d[\s\-]?\d[\s\-]?\d\b',
        '[REDACTED]',
        text
    )
    
    # International format: +20 followed by 10/11/12/15 and 8 digits
    text = re.sub(
        r'\+20[\s\-]?(10|11|12|15)[\s\-]?\d[\s\-]?\d[\s\-]?\d[\s\-]?\d[\s\-]?\d[\s\-]?\d[\s\-]?\d[\s\-]?\d\b',
        '[REDACTED]',
        text
    )
    
    return text


# ---- Request/Response Models ----

class ConversationView(BaseModel):
    """Conversation with its current mode and messages."""
    
    conversation_id: str
    mode: Mode
    messages: list[ChatMessage]


class ChatTurnRequest(BaseModel):
    """Customer message in a conversation."""
    
    text: str = Field(
        ...,
        min_length=1,
        max_length=2000,
        description="Customer message text"
    )


# ---- Helper Functions ----

def build_unit_cards(
    listing_ids: list[str],
    lead_state,  # LeadState | None
    listing_repo: ListingRepo,
    finance: Finance,
) -> list[UnitCard]:
    """Build UnitCards from listing IDs.
    
    For each listing:
    - Retrieve listing from repository
    - Get first available payment plan
    - Build financial plan using finance service
    - Find affordability info from lead_state if available
    - Return UnitCard
    
    Handles errors gracefully - skips problematic listings rather than failing entire request.
    
    Args:
        listing_ids: List of listing IDs to build cards for
        lead_state: Optional LeadState with affordability information
        listing_repo: Listing repository service
        finance: Finance calculator service
        
    Returns:
        List of UnitCard objects
    """
    cards = []
    
    for listing_id in listing_ids:
        try:
            # Get listing
            listing = listing_repo.get(listing_id)
            if not listing:
                logger.warning(f"Listing {listing_id} not found, skipping card")
                continue
            
            # Get payment plans
            plans = listing_repo.plans_for(listing_id)
            if not plans:
                logger.warning(f"No plans for listing {listing_id}, skipping card")
                continue
            
            # Use first plan
            first_plan = plans[0]
            
            # Build financial plan
            try:
                plan_result = finance.build_plan(listing, first_plan)
            except NotImplementedError:
                # FakeFinance doesn't implement build_plan yet
                logger.debug(f"Finance service not implemented, skipping card for {listing_id}")
                continue
            
            # Find affordability from lead_state
            # Note: LeadState.affordability contains AffordabilityEntry objects,
            # not full AffordabilityResult. For now, we can't reconstruct the full
            # affordability details without calling finance.affordability() again.
            affordability = None
            if lead_state and hasattr(lead_state, 'affordability'):
                for entry in lead_state.affordability:
                    if entry.listing_id == listing_id and entry.plan_id == first_plan.plan_id:
                        # We found a matching entry but can't build full AffordabilityResult
                        # from just the entry. Setting to None for now.
                        # Real implementation would call finance.affordability() here
                        # or cache the full results in lead_state
                        break
            
            # Build card
            cards.append(UnitCard(
                listing=listing,
                plan=plan_result,
                affordability=affordability
            ))
            
        except Exception:
            logger.exception(f"Error building card for listing {listing_id}")
            continue
    
    return cards


def _turn_sources(agent_turn) -> list[SourceRef] | None:
    """The turn's source chips, or None. Agents built before contracts-v2.1 have none."""
    sources = getattr(agent_turn, "sources", None)
    if not isinstance(sources, list) or not sources:
        return None
    return [s if isinstance(s, SourceRef) else SourceRef.model_validate(s) for s in sources]


# ---- API Endpoints ----

@router.post(
    "",
    response_model=ConversationView,
    status_code=status.HTTP_201_CREATED,
    summary="Create new conversation",
    description="Create a new conversation with AI greeting. Customer only.",
    responses={
        201: {"description": "Conversation created with AI greeting"},
        401: {"description": "Not authenticated"},
        403: {"description": "Not a customer"},
    },
    tags=["conversations"],
)
def create_conversation(
    user: Annotated[dict, Depends(require_role("customer"))],
    store: Annotated[RealConversationStore, Depends(get_conversation_store)],
) -> ConversationView:
    """Create new conversation with AI greeting."""
    # 1. Create conversation
    conversation_id = store.create(user["user_id"])
    
    # 2. Add AI greeting
    greeting = "أهلاً! أنا مساعد AqarAI. ممكن أساعدك تلاقي وحدة سكنية مناسبة ليك؟"
    store.add_message(
        conversation_id=conversation_id,
        role="ai",
        text=greeting,
        card_listing_ids=None
    )
    
    # 3. Return ConversationView
    messages = store.messages(conversation_id)
    mode = store.get_mode(conversation_id)
    
    logger.info(f"Created conversation {conversation_id} for user {user['user_id']}")
    
    return ConversationView(
        conversation_id=conversation_id,
        mode=mode,
        messages=messages
    )


@router.get(
    "/mine",
    response_model=ConversationView,
    summary="Get my conversation",
    description=(
        "The authenticated customer's latest conversation. 404 when there is none yet: "
        "the frontend then calls POST /conversations. Customer only."
    ),
    responses={
        200: {"description": "Latest conversation"},
        401: {"description": "Not authenticated"},
        403: {"description": "Not a customer"},
        404: {"description": "No conversation yet"},
    },
    tags=["conversations"],
)
def get_my_conversation(
    user: Annotated[dict, Depends(require_role("customer"))],
    db: Annotated[Session, Depends(get_session)],
    store: Annotated[RealConversationStore, Depends(get_conversation_store)],
) -> ConversationView:
    """The customer's most recent conversation (frontend/lib/api.ts myConversation)."""
    row = db.execute(
        text("""
            SELECT conversation_id
            FROM conversations
            WHERE user_id = :user_id
            ORDER BY updated_at DESC, created_at DESC
            LIMIT 1
        """),
        {"user_id": user["user_id"]}
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail="No conversation yet")

    return ConversationView(
        conversation_id=row.conversation_id,
        mode=store.get_mode(row.conversation_id),
        messages=store.messages(row.conversation_id),
    )


@router.get(
    "/{conversation_id}",
    response_model=ConversationView,
    summary="Get conversation by ID",
    description="Get a single conversation. Customer can read their own, broker can read any.",
    responses={
        200: {"description": "Conversation retrieved"},
        401: {"description": "Not authenticated"},
        403: {"description": "Access denied - not owner and not broker"},
        404: {"description": "Conversation not found"},
    },
    tags=["conversations"],
)
def get_conversation(
    conversation_id: str,
    user: Annotated[dict, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_session)],
    store: Annotated[RealConversationStore, Depends(get_conversation_store)],
    after: Annotated[str | None, Query(description="Return only messages after this message_id")] = None,
) -> ConversationView:
    """Get conversation by ID with ownership check."""
    # Verify conversation exists and get owner
    result = db.execute(
        text("SELECT user_id FROM conversations WHERE conversation_id = :conversation_id"),
        {"conversation_id": conversation_id}
    ).fetchone()
    
    if not result:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found"
        )
    
    # Check access: owner can read their conversation, broker can read any
    if user["role"] == "customer" and result.user_id != user["user_id"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied"
        )
    
    # Get messages and mode
    messages = store.messages(conversation_id, after=after)
    mode = store.get_mode(conversation_id)
    
    logger.info(f"User {user['user_id']} retrieved conversation {conversation_id}")
    
    return ConversationView(
        conversation_id=conversation_id,
        mode=mode,
        messages=messages
    )


@router.post(
    "/{conversation_id}/messages",
    response_model=ConversationView,
    summary="Send message to conversation",
    description="Send a message and get AI response. Customer only. Includes PII sanitization and broker takeover protection.",
    responses={
        200: {"description": "Message sent and response received"},
        401: {"description": "Not authenticated"},
        403: {"description": "Access denied - not owner or not customer"},
        404: {"description": "Conversation not found"},
        422: {"description": "Validation error"},
    },
    tags=["conversations"],
)
def send_message(
    conversation_id: str,
    request: ChatTurnRequest,
    user: Annotated[dict, Depends(require_role("customer"))],
    db: Annotated[Session, Depends(get_session)],
    store: Annotated[RealConversationStore, Depends(get_conversation_store)],
    agent: Annotated[Agent, Depends(get_agent)],
    listing_repo: Annotated[ListingRepo, Depends(get_listing_repo)],
    finance: Annotated[Finance, Depends(get_finance)],
) -> ConversationView:
    """Send message and get AI response with full chat flow."""
    # 1. Verify ownership
    result = db.execute(
        text("SELECT user_id FROM conversations WHERE conversation_id = :conversation_id"),
        {"conversation_id": conversation_id}
    ).fetchone()
    
    if not result:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found"
        )
    
    if result.user_id != user["user_id"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied"
        )
    
    # 2. Store user message
    store.add_message(conversation_id, "user", request.text, None)
    logger.info(f"User message added to conversation {conversation_id}")
    
    # 3. Check mode - if not AI_ACTIVE, AI stays silent
    mode_before = store.get_mode(conversation_id)
    if mode_before != Mode.AI_ACTIVE:
        logger.info(f"Conversation {conversation_id} mode is {mode_before.value}, AI stays silent")
        messages = store.messages(conversation_id)
        return ConversationView(
            conversation_id=conversation_id,
            mode=mode_before,
            messages=messages
        )
    
    # 4. Capture version BEFORE agent call (optimistic locking for race protection)
    version_result = db.execute(
        text("SELECT version FROM conversations WHERE conversation_id = :conversation_id"),
        {"conversation_id": conversation_id}
    ).fetchone()
    version_before = version_result.version
    
    # 5. Sanitize PII before sending to agent
    sanitized_text = sanitize_pii(request.text)
    logger.debug(f"Sanitized user message for conversation {conversation_id}")
    
    # 6. Call agent
    try:
        agent_turn = agent.run_turn(conversation_id, sanitized_text)
        logger.info(f"Agent completed turn for conversation {conversation_id}")
    except Exception as e:
        # Check if it's LLMRateLimitError
        if e.__class__.__name__ == "LLMRateLimitError":
            logger.warning(f"LLM rate limit hit for conversation {conversation_id}")
            # Add system message
            store.add_message(conversation_id, "system", "try again in a moment", None)
            messages = store.messages(conversation_id)
            return ConversationView(
                conversation_id=conversation_id,
                mode=mode_before,
                messages=messages
            )
        # Re-raise other exceptions
        raise
    
    # 7. Check mode and version AFTER agent call (race condition protection)
    result_after = db.execute(
        text("SELECT mode, version FROM conversations WHERE conversation_id = :conversation_id"),
        {"conversation_id": conversation_id}
    ).fetchone()
    
    mode_after = Mode(result_after.mode)
    version_after = result_after.version
    
    # 8. Only store AI reply if mode still AI_ACTIVE and version unchanged
    if mode_after == Mode.AI_ACTIVE and version_after == version_before:
        store.add_message(
            conversation_id,
            "ai",
            agent_turn.reply_text,
            agent_turn.card_listing_ids,
            sources=_turn_sources(agent_turn),
        )
        logger.info(f"AI response stored for conversation {conversation_id}")
    else:
        logger.warning(
            f"Broker takeover detected for conversation {conversation_id}: "
            f"mode={mode_after.value}, version changed from {version_before} to {version_after}. "
            f"AI response dropped."
        )
    
    # 9. Build UnitCards for messages with card_listing_ids
    messages = store.messages(conversation_id)
    messages_with_cards = []
    
    for msg in messages:
        cards = []
        # Only build cards for the last AI message (the one we just added)
        if msg.role == "ai" and msg == messages[-1] and hasattr(agent_turn, 'card_listing_ids') and agent_turn.card_listing_ids:
            cards = build_unit_cards(
                agent_turn.card_listing_ids,
                agent_turn.lead_state if hasattr(agent_turn, 'lead_state') else None,
                listing_repo,
                finance
            )
        
        messages_with_cards.append(ChatMessage(
            message_id=msg.message_id,
            role=msg.role,
            text=msg.text,
            created_at=msg.created_at,
            cards=cards,
            sources=msg.sources,
        ))
    
    return ConversationView(
        conversation_id=conversation_id,
        mode=mode_after,
        messages=messages_with_cards
    )
