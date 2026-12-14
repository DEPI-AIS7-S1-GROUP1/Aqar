"""Conversations API endpoints.

Provides conversation management and chat messaging with AI.
Implements S2-M2-05 task requirements.
"""

import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as TurnTimeout
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.agent.nodes.guard import NEUTRAL_FALLBACK
from app.agent.nodes.handoff import (
    HANDOFF_MESSAGE_ASK_CONTACT,
    HANDOFF_MESSAGE_WITH_PHONE,
)
from app.contracts import (
    AffordabilityResult,
    ChatMessage,
    LeadState,
    Mode,
    Slots,
    SourceRef,
    UnitCard,
)
from app.core.auth import get_current_user, public_listing, require_role
from app.core.db import get_session
from app.services.conversation_store import (
    RealConversationStore,
    get_conversation_store,
)
from app.services.interfaces import Agent, AgentTurn, Finance, ListingRepo
from app.services.registry import get_agent, get_finance, get_listing_repo

logger = logging.getLogger(__name__)

# A chat turn never hangs the request: after this many seconds the customer gets the
# normal fallback reply (HTTP 200). The late turn finishes in the background; its reply
# is dropped. Override with AGENT_TURN_TIMEOUT_S.
DEFAULT_AGENT_TURN_TIMEOUT_S = 45.0
_TURN_EXECUTOR = ThreadPoolExecutor(max_workers=8, thread_name_prefix="agent-turn")


def _turn_timeout_s() -> float:
    try:
        return float(os.getenv("AGENT_TURN_TIMEOUT_S") or DEFAULT_AGENT_TURN_TIMEOUT_S)
    except ValueError:
        return DEFAULT_AGENT_TURN_TIMEOUT_S


def _run_turn_with_timeout(agent: Agent, conversation_id: str, text: str) -> AgentTurn:
    """agent.run_turn with a time limit; errors from the turn are raised as before."""
    timeout = _turn_timeout_s()
    future = _TURN_EXECUTOR.submit(agent.run_turn, conversation_id, text)
    try:
        return future.result(timeout=timeout)
    except TurnTimeout:
        # One line, no user text.
        logger.warning("agent turn timed out after %.0fs conversation=%s", timeout,
                       conversation_id)
        turn = AgentTurn()
        turn.reply_text, turn.card_listing_ids, turn.sources = NEUTRAL_FALLBACK, [], None
        turn.mode = Mode.AI_ACTIVE
        return turn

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

_STATUS_ORDER = {"fit": 0, "tight": 1, "unknown": 2, "not_fit": 3}
# AffordabilityResult.reason must hold no digits. Used for units whose plan cannot be
# computed (no plan, or no published down payment) so the card still gets a badge.
_REASON_NO_PLAN = "خطة السداد للوحدة دي مش منشورة كاملة، فمش هنقدر نحكم دلوقتي."
FLAG_PLAN_NOT_PUBLISHED = "plan_not_published"


def _unknown_affordability(listing_id: str, plan_id: str, missing: list[str]) -> AffordabilityResult:
    return AffordabilityResult(
        listing_id=listing_id,
        plan_id=plan_id,
        status="unknown",
        reason=_REASON_NO_PLAN,
        flags=[FLAG_PLAN_NOT_PUBLISHED],
        missing_fields=missing or ["payment_plan"],
    )


def _card_for(listing, plans, slots: Slots, finance: Finance) -> UnitCard:
    """The listing with its best plan for this customer (fit, tight, unknown, not_fit).

    Unknown is a result, never null: a listing with no plan, or whose plans the
    calculator cannot build (inputs not published), gets status "unknown" with flags.
    Only a calculator that is not implemented at all (the fake) leaves it null.
    """
    best = None  # (rank, index, plan_result, affordability)
    not_computable: list[str] | None = None
    for index, payment_plan in enumerate(plans):
        try:
            built = finance.build_plan(listing, payment_plan)
        except NotImplementedError:
            continue
        except ValueError as exc:  # PlanNotComputable
            if not_computable is None:
                not_computable = list(getattr(exc, "missing_fields", None) or [])
            continue
        try:
            affordability = finance.affordability(slots, built)
        except NotImplementedError:
            affordability = None
        rank = _STATUS_ORDER.get(affordability.status, 2) if affordability else 2
        if best is None or (rank, index) < best[:2]:
            best = (rank, index, built, affordability)
    if best is not None:
        return UnitCard(listing=listing, plan=best[2], affordability=best[3])
    if not plans:
        return UnitCard(listing=listing, affordability=_unknown_affordability(
            listing.listing_id, "none", ["payment_plan"]))
    if not_computable is not None:
        return UnitCard(listing=listing, affordability=_unknown_affordability(
            listing.listing_id, plans[0].plan_id, not_computable))
    return UnitCard(listing=listing)


def build_unit_cards(
    listing_ids: list[str],
    slots: Slots | None,
    listing_repo: ListingRepo,
    finance: Finance,
) -> list[UnitCard]:
    """One UnitCard per listing id, in order; unknown listings are skipped.

    Affordability uses the customer's CONFIRMED slots (finance.affordability).
    Errors skip one card rather than failing the whole request.
    """
    slots = slots if isinstance(slots, Slots) else Slots()
    cards = []
    for listing_id in listing_ids:
        try:
            listing = listing_repo.get(listing_id)
            if not listing:
                logger.warning("Listing %s not found, skipping card", listing_id)
                continue
            # Chat cards go to customers: no internal notes.
            cards.append(_card_for(public_listing(listing), listing_repo.plans_for(listing_id),
                                   slots, finance))
        except Exception:
            logger.exception("Error building card for listing %s", listing_id)
    return cards


def _lead_slots(db: Session, conversation_id: str) -> Slots:
    """The lead's current slots (leads.slots), or empty slots when there is no lead yet."""
    try:
        row = db.execute(
            text("SELECT slots FROM leads WHERE conversation_id = :c"),
            {"c": conversation_id},
        ).fetchone()
        data = getattr(row, "slots", None) if row is not None else None
        return Slots.model_validate(data) if isinstance(data, dict) else Slots()
    except (SQLAlchemyError, ValidationError):
        logger.warning("Could not read lead slots for conversation %s", conversation_id)
        return Slots()


def _with_cards(
    messages: list[ChatMessage],
    card_ids: dict[str, list[str]],
    slots: Slots | None,
    listing_repo: ListingRepo,
    finance: Finance,
) -> list[ChatMessage]:
    """Rebuild each AI message's cards from the listing ids saved with it."""
    result = []
    for msg in messages:
        ids = card_ids.get(msg.message_id) or []
        cards = build_unit_cards(ids, slots, listing_repo, finance) if msg.role == "ai" and ids else []
        result.append(msg.model_copy(update={"cards": cards}))
    return result


def _card_ids(store, conversation_id: str) -> dict[str, list[str]]:
    reader = getattr(store, "card_listing_ids", None)
    return reader(conversation_id) if callable(reader) else {}


def _turn_sources(agent_turn) -> list[SourceRef] | None:
    """The turn's source chips, or None. Agents built before contracts-v2.1 have none."""
    sources = getattr(agent_turn, "sources", None)
    if not isinstance(sources, list) or not sources:
        return None
    return [s if isinstance(s, SourceRef) else SourceRef.model_validate(s) for s in sources]


def _turn_quick_replies(agent_turn) -> list[str] | None:
    """The turn's quick-reply chips, or None. Agents built before contracts-v2.4 have none."""
    chips = getattr(agent_turn, "quick_replies", None)
    if not isinstance(chips, list) or not chips:
        return None
    return [str(chip) for chip in chips if str(chip).strip()] or None


# ---- API Endpoints ----

@router.post(
    "",
    response_model=ConversationView,
    status_code=status.HTTP_201_CREATED,
    summary="Create new conversation",
    description=(
        "Create a new conversation with AI greeting, or return the customer's open one "
        "(200) so the chat never has two. Customer only."
    ),
    responses={
        200: {"description": "The customer's existing open conversation"},
        201: {"description": "Conversation created with AI greeting"},
        401: {"description": "Not authenticated"},
        403: {"description": "Not a customer"},
    },
    tags=["conversations"],
)
def create_conversation(
    user: Annotated[dict, Depends(require_role("customer"))],
    store: Annotated[RealConversationStore, Depends(get_conversation_store)],
    response: Response,
) -> ConversationView:
    """Create new conversation with AI greeting (or reuse the open one)."""
    # 1. Reuse the customer's open conversation, or create one (one at a time per user)
    get_or_create = getattr(store, "get_or_create", None)
    if callable(get_or_create):
        conversation_id, created = get_or_create(user["user_id"])
    else:  # test doubles without get_or_create
        conversation_id, created = store.create(user["user_id"]), True
    if not created:
        response.status_code = status.HTTP_200_OK
        return ConversationView(conversation_id=conversation_id,
                                mode=store.get_mode(conversation_id),
                                messages=store.messages(conversation_id))

    # 2. Add AI greeting
    greeting = "أهلاً! أنا مساعد دار. ممكن أساعدك تلاقي وحدة سكنية مناسبة ليك؟"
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
    listing_repo: Annotated[ListingRepo, Depends(get_listing_repo)],
    finance: Annotated[Finance, Depends(get_finance)],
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

    conversation_id = row.conversation_id
    return ConversationView(
        conversation_id=conversation_id,
        mode=store.get_mode(conversation_id),
        messages=_with_cards(store.messages(conversation_id), _card_ids(store, conversation_id),
                             _lead_slots(db, conversation_id), listing_repo, finance),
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
    listing_repo: Annotated[ListingRepo, Depends(get_listing_repo)],
    finance: Annotated[Finance, Depends(get_finance)],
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
    
    # Get messages (cards rebuilt from the listing ids saved with each AI message) and mode
    messages = _with_cards(store.messages(conversation_id, after=after),
                           _card_ids(store, conversation_id),
                           _lead_slots(db, conversation_id), listing_repo, finance)
    mode = store.get_mode(conversation_id)
    
    logger.info(f"User {user['user_id']} retrieved conversation {conversation_id}")
    
    return ConversationView(
        conversation_id=conversation_id,
        mode=mode,
        messages=messages
    )


def _has_consented_phone(db: Session, user_id: str) -> bool:
    """True when the customer saved a phone and agreed to be contacted on it."""
    try:
        row = db.execute(
            text("SELECT 1 FROM user_contacts WHERE user_id = :user_id "
                 "AND contact_consent AND phone IS NOT NULL"),
            {"user_id": user_id},
        ).fetchone()
    except SQLAlchemyError:
        return False
    return row is not None


def _handoff_reply(db: Session, user_id: str, reply: str) -> str:
    """The agent never sees contact details, so the API picks the handoff wording."""
    if reply == HANDOFF_MESSAGE_ASK_CONTACT and _has_consented_phone(db, user_id):
        return HANDOFF_MESSAGE_WITH_PHONE
    return reply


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
        messages = _with_cards(store.messages(conversation_id), _card_ids(store, conversation_id),
                               _lead_slots(db, conversation_id), listing_repo, finance)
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
    # End this request's read transaction before the (slow) agent call: an open
    # transaction holds a snapshot that DDL such as CREATE INDEX CONCURRENTLY (checkpoint
    # setup) waits for, and the agent would wait for it in turn.
    db.commit()

    # 5. Sanitize PII before sending to agent
    sanitized_text = sanitize_pii(request.text)
    logger.debug(f"Sanitized user message for conversation {conversation_id}")
    
    # 6. Call agent
    try:
        agent_turn = _run_turn_with_timeout(agent, conversation_id, sanitized_text)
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
    stored_reply = mode_after == Mode.AI_ACTIVE and version_after == version_before
    if stored_reply:
        handed_off = getattr(agent_turn, "mode", Mode.AI_ACTIVE) == Mode.HANDOFF_PENDING
        reply_text = (_handoff_reply(db, user["user_id"], agent_turn.reply_text)
                      if handed_off else agent_turn.reply_text)
        store.add_message(
            conversation_id,
            "ai",
            reply_text,
            agent_turn.card_listing_ids,
            sources=_turn_sources(agent_turn),
        )
        logger.info(f"AI response stored for conversation {conversation_id}")
        if handed_off:
            # The broker list and the chat read conversations.mode: without this the
            # lead kept showing "الـ AI شغال" after "عايز أكلم حد من الفريق".
            store.set_mode(conversation_id, Mode.HANDOFF_PENDING)
            mode_after = Mode.HANDOFF_PENDING
    else:
        logger.warning(
            f"Broker takeover detected for conversation {conversation_id}: "
            f"mode={mode_after.value}, version changed from {version_before} to {version_after}. "
            f"AI response dropped."
        )
    
    # 9. Rebuild cards for every AI message from the listing ids saved with it
    lead_state = getattr(agent_turn, "lead_state", None)
    slots = lead_state.slots if isinstance(lead_state, LeadState) else _lead_slots(db, conversation_id)
    card_ids = _card_ids(store, conversation_id)
    messages = store.messages(conversation_id)
    if not card_ids and messages and messages[-1].role == "ai" and agent_turn.card_listing_ids:
        # Stores without card_listing_ids() (test doubles): the turn's cards still show.
        card_ids = {messages[-1].message_id: list(agent_turn.card_listing_ids)}
    messages_with_cards = _with_cards(messages, card_ids, slots, listing_repo, finance)
    chips = _turn_quick_replies(agent_turn)
    if chips and stored_reply and messages_with_cards and messages_with_cards[-1].role == "ai":
        # contracts-v2.4: chips belong to the newest AI reply only (not stored).
        messages_with_cards[-1] = messages_with_cards[-1].model_copy(
            update={"quick_replies": chips})

    return ConversationView(
        conversation_id=conversation_id,
        mode=mode_after,
        messages=messages_with_cards
    )
