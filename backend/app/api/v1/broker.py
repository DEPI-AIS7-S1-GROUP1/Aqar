"""S2-M5-05 broker endpoints: leads list, lead brief, takeover, messages, release, close.
S2-M5-06 adds GET /analytics (see app/services/analytics.py).

Owner: Member 5. Services are reached only through get_xxx() / dependencies:
conversation messages through ``get_conversation_store()``, the AI through
``get_agent()``, lead reads and guarded mode changes through ``get_broker_lead_repo()``.

Mode rules live in app/services/broker_leads.py (TAKEOVER_FROM and friends).
Wrong mode, or losing a race with another broker or an AI turn, is HTTP 409.
Errors use the shared envelope (HTTPException is converted by app.core.errors).

Privacy: no message text, brief or slot value is logged here.
"""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status

from app.contracts import (
    AnalyticsResult,
    Band,
    ChatMessage,
    ChatTurnRequest,
    LeadBrief,
    LeadSummary,
    Mode,
)
from app.core.auth import require_role
from app.services.analytics import (
    AnalyticsRepo,
    build_analytics,
    get_analytics_repo,
    source_name,
)
from app.services.broker_leads import (
    CLOSE_FROM,
    RELEASE_FROM,
    TAKEOVER_FROM,
    BrokerLeadRepo,
    LeadNotFound,
    ModeConflict,
    get_broker_lead_repo,
)
from app.services.interfaces import Agent, ConversationStore
from app.services.registry import get_agent, get_conversation_store

logger = logging.getLogger(__name__)

router = APIRouter()

broker_only = require_role("broker")  # one object, so tests can override it
Broker = Annotated[dict, Depends(broker_only)]
Leads = Annotated[BrokerLeadRepo, Depends(get_broker_lead_repo)]
Analytics = Annotated[AnalyticsRepo, Depends(get_analytics_repo)]

_NOT_FOUND = HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Lead not found")


def _conflict(current: Mode, action: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=f"Cannot {action}: conversation is {current.value}",
    )


def _move(leads: BrokerLeadRepo, lead_id: str, allowed, to: Mode, broker_id: str,
          action: str) -> LeadSummary:
    try:
        return leads.transition(lead_id, allowed, to, broker_id)
    except LeadNotFound:
        raise _NOT_FOUND
    except ModeConflict as exc:
        raise _conflict(exc.current, action)


@router.get("/leads", response_model=list[LeadSummary],
            summary="Leads sorted by score (highest first)")
def list_leads(_: Broker, leads: Leads, band: Band | None = None) -> list[LeadSummary]:
    return leads.list_leads(band)


@router.get("/leads/{lead_id}", response_model=LeadBrief,
            summary="The handoff brief of one lead, or its current state before a handoff")
def get_lead(lead_id: str, _: Broker, leads: Leads) -> LeadBrief:
    if leads.get_summary(lead_id) is None:
        raise _NOT_FOUND
    # Before a handoff the broker still needs the lead, to read it and take over:
    # build the brief from the current lead state (trigger "in_progress").
    brief = leads.get_brief(lead_id) or leads.current_brief(lead_id)
    if brief is None:
        raise _NOT_FOUND
    return brief


@router.post("/leads/{lead_id}/takeover", response_model=LeadSummary,
             summary="Take over: AI_ACTIVE or HANDOFF_PENDING -> HUMAN_ACTIVE")
def takeover(lead_id: str, user: Broker, leads: Leads,
             agent: Annotated[Agent, Depends(get_agent)]) -> LeadSummary:
    summary = _move(leads, lead_id, TAKEOVER_FROM, Mode.HUMAN_ACTIVE, user["user_id"],
                    "take over")
    try:
        agent.resume_after_takeover(summary.conversation_id, user["user_id"])
    except Exception as exc:  # noqa: BLE001  the mode change is already saved: do not undo the takeover
        logger.warning("resume_after_takeover failed: %s", type(exc).__name__)
    return summary


@router.post("/leads/{lead_id}/messages", response_model=ChatMessage,
             status_code=status.HTTP_201_CREATED,
             summary="Broker message: only while HUMAN_ACTIVE")
def send_message(lead_id: str, request: ChatTurnRequest, _: Broker, leads: Leads,
                 store: Annotated[ConversationStore, Depends(get_conversation_store)]
                 ) -> ChatMessage:
    summary = leads.get_summary(lead_id)
    if summary is None:
        raise _NOT_FOUND
    if summary.mode != Mode.HUMAN_ACTIVE:
        raise _conflict(summary.mode, "send a broker message")
    return store.add_message(summary.conversation_id, "broker", request.text)


@router.post("/leads/{lead_id}/release", response_model=LeadSummary,
             summary="Give the chat back to the AI: HUMAN_ACTIVE -> AI_ACTIVE")
def release(lead_id: str, user: Broker, leads: Leads,
            agent: Annotated[Agent, Depends(get_agent)]) -> LeadSummary:
    summary = _move(leads, lead_id, RELEASE_FROM, Mode.AI_ACTIVE, user["user_id"], "release")
    try:
        agent.release_to_ai(summary.conversation_id)
    except Exception as exc:  # noqa: BLE001  the mode change is already saved: do not undo the release
        logger.warning("release_to_ai failed: %s", type(exc).__name__)
    return summary


@router.post("/leads/{lead_id}/close", response_model=LeadSummary,
             summary="Close the conversation")
def close(lead_id: str, user: Broker, leads: Leads) -> LeadSummary:
    return _move(leads, lead_id, CLOSE_FROM, Mode.CLOSED, user["user_id"], "close")


@router.get("/analytics", response_model=AnalyticsResult,
            summary="Dashboard numbers: leads by band, top areas, top listings (cached 30 s)")
def analytics(_: Broker, repo: Analytics) -> AnalyticsResult:
    return build_analytics(repo, source_name())
