"""Complete LangGraph workflow with interruptible, resumable human handoff."""

from __future__ import annotations

from enum import Enum
from typing import Any, TypedDict, get_args

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command
from pydantic import BaseModel

from app import contracts
from app.agent.deps import AgentDeps, get_deps
from app.agent.nodes.answer import answer_node
from app.agent.nodes.ask import ask_node
from app.agent.nodes.extract import extract_node
from app.agent.nodes.handoff import handoff_interrupt_node, handoff_node
from app.agent.nodes.match import match_node
from app.agent.nodes.respond import respond_node
from app.agent.nodes.router import route_node
from app.agent.nodes.score import score_node
from app.agent.nodes.validate import validate_node
from app.contracts import LeadState, Mode, SourceRef
from app.services.interfaces import AgentTurn


class _AgentState(TypedDict, total=False):
    """State carried across customer turns and human interrupt/resume."""

    conversation_id: str
    user_text: str
    lead_state: LeadState
    reply_text: str
    card_listing_ids: list[str]
    sources: list[SourceRef] | None
    slot_patch: Any
    asking_attempts: int
    ask_slot: str | None
    asked_slot: str | None  # the slot the previous AI turn asked about
    question: str | None
    intent: Any
    route: str
    response_context: str
    requested_listing_id: str
    lead_brief: Any
    broker_id: str
    sensitive_topic: bool
    ai_failure: bool


def checkpoint_types() -> list[tuple[str, str]]:
    """(module, class name) of every app.contracts type the graph state can hold.

    Includes enums and parametrized generics such as ``Slot[float]``, found by walking
    model field annotations. Registered with the checkpoint serializer so LangGraph
    never warns about, or (in strict mode) blocks, our own types.
    """
    seen: set[tuple[str, str]] = set()

    def visit(tp: Any) -> None:
        for arg in get_args(tp):
            visit(arg)
        if not isinstance(tp, type) or not issubclass(tp, (BaseModel, Enum)):
            return
        if not tp.__module__.startswith("app."):
            return
        key = (tp.__module__, tp.__name__)
        if key in seen:
            return
        seen.add(key)
        if issubclass(tp, BaseModel):
            for field in tp.model_fields.values():
                visit(field.annotation)

    for obj in vars(contracts).values():
        if isinstance(obj, type):
            visit(obj)
    return sorted(seen)


def _checkpointer() -> InMemorySaver:
    return InMemorySaver(serde=JsonPlusSerializer(allowed_msgpack_modules=checkpoint_types()))


def _router_passthrough(state: _AgentState) -> _AgentState:
    return state


class RealAgent:
    """Agent graph using registry-backed services and an in-memory checkpoint."""

    def __init__(self, deps: AgentDeps | None = None) -> None:
        self.deps = deps if deps is not None else get_deps()
        workflow = StateGraph(_AgentState)
        workflow.add_node("extract", extract_node)
        workflow.add_node("validate", validate_node)
        workflow.add_node("score", lambda state: score_node(state, self.deps.lead_store))
        workflow.add_node("router", _router_passthrough)
        workflow.add_node("ask", ask_node)
        workflow.add_node("match", lambda state: match_node(state, deps=self.deps))
        workflow.add_node("answer", lambda state: answer_node(state, deps=self.deps))
        workflow.add_node("respond", lambda state: respond_node(state, deps=self.deps))
        workflow.add_node("handoff", lambda state: handoff_node(
            state, lead_store=self.deps.lead_store
        ))
        # Keep side effects in the preceding completed node. LangGraph replays an
        # interrupted node from its beginning, so this node only waits and resumes.
        workflow.add_node("handoff_wait", lambda state: handoff_interrupt_node(
            state, lead_store=self.deps.lead_store
        ))

        workflow.add_edge(START, "extract")
        workflow.add_edge("extract", "validate")
        workflow.add_edge("validate", "score")
        workflow.add_edge("score", "router")
        workflow.add_conditional_edges(
            "router",
            route_node,
            {"ask": "ask", "match": "match", "answer": "answer", "handoff": "handoff"},
        )
        workflow.add_edge("ask", "respond")
        workflow.add_edge("match", "respond")
        workflow.add_edge("answer", "respond")
        workflow.add_edge("respond", END)
        workflow.add_edge("handoff", "handoff_wait")
        workflow.add_edge("handoff_wait", END)
        self.graph = workflow.compile(checkpointer=_checkpointer())

    def run_turn(self, conversation_id: str, text: str) -> AgentTurn:
        """Run one customer turn, preserving state and stopping after takeover."""
        config = {"configurable": {"thread_id": conversation_id}}
        snapshot = self.graph.get_state(config)
        previous = dict(snapshot.values or {})
        prior_lead = previous.get("lead_state")
        if isinstance(prior_lead, LeadState) and prior_lead.mode != Mode.AI_ACTIVE:
            # While a broker owns the conversation, no node or LLM is invoked.
            if prior_lead.mode == Mode.HUMAN_ACTIVE:
                previous["reply_text"] = ""
            return self._to_turn(previous)

        lead_state = prior_lead if isinstance(prior_lead, LeadState) else LeadState(
            conversation_id=conversation_id,
            lead_id=f"lead_{conversation_id}",
        )
        initial = previous
        initial.update({
            # ask_slot is reset below; keep last turn's question so a bare "ايوه"
            # or a bare amount can be read as the answer to it (validate node).
            "asked_slot": previous.get("ask_slot"),
            "conversation_id": conversation_id,
            "user_text": text,
            "lead_state": lead_state,
            "reply_text": "",
            "card_listing_ids": [],
            "sources": None,
            "slot_patch": None,
            "question": None,
            "ask_slot": None,
            "route": "",
            "requested_listing_id": previous.get("requested_listing_id", ""),
        })
        result = self.graph.invoke(initial, config)
        return self._to_turn(result)

    def resume_after_takeover(self, conversation_id: str, broker_id: str) -> AgentTurn:
        """Resume the pending interrupt with broker identity and stop AI replies."""
        config = {"configurable": {"thread_id": conversation_id}}
        snapshot = self.graph.get_state(config)
        values = dict(snapshot.values or {})
        lead_state = values.get("lead_state")
        if not isinstance(lead_state, LeadState):
            return self._to_turn(values)
        if lead_state.mode == Mode.HUMAN_ACTIVE:
            values["reply_text"] = ""
            return self._to_turn(values)
        if lead_state.mode != Mode.HANDOFF_PENDING:
            return self._to_turn(values)

        result = self.graph.invoke(Command(resume={"broker_id": broker_id}), config)
        result = dict(result)
        result["reply_text"] = ""
        return self._to_turn(result)

    @staticmethod
    def _to_turn(state: dict[str, Any]) -> AgentTurn:
        lead_state = state.get("lead_state")
        if not isinstance(lead_state, LeadState):
            lead_state = LeadState(
                conversation_id=str(state.get("conversation_id", "unknown")),
                lead_id=f"lead_{state.get('conversation_id', 'unknown')}",
            )
        turn = AgentTurn()
        turn.reply_text = str(state.get("reply_text", ""))
        turn.card_listing_ids = list(state.get("card_listing_ids", []))
        turn.sources = list(state.get("sources") or []) or None
        turn.lead_state = lead_state
        turn.mode = lead_state.mode
        return turn
