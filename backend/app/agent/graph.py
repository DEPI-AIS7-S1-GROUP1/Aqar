"""Complete LangGraph workflow with interruptible, resumable human handoff."""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable
from contextvars import ContextVar
from enum import Enum
from typing import Any, TypedDict, get_args

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command
from pydantic import BaseModel

from app import contracts
from app.agent import llm
from app.agent.deps import AgentDeps, get_deps
from app.agent.nodes.answer import answer_node
from app.agent.nodes.ask import ask_node
from app.agent.nodes.explain import explain_node, explain_turn
from app.agent.nodes.extract import extract_node
from app.agent.nodes.handoff import handoff_interrupt_node, handoff_node
from app.agent.nodes.match import match_node
from app.agent.nodes.respond import respond_node
from app.agent.nodes.router import route_node
from app.agent.nodes.scope import classify_message, extractor_says_off_topic, scope_node
from app.agent.nodes.score import score_node
from app.agent.nodes.validate import validate_node
from app.contracts import Intent, LeadState, Mode, SlotPatch, SourceRef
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
    changed_slots: list[str]  # slots this message changed (validate node)
    authorized_numbers: list[str]  # numbers sourced by the answer node (passages)
    answer_stats: dict[str, Any] | None  # hits, top_score, guard: for the answer log line
    question: str | None
    intent: Any
    route: str
    response_context: str
    requested_listing_id: str
    lead_brief: Any
    broker_id: str
    sensitive_topic: bool
    ai_failure: bool
    guard_fallback: bool  # this turn's reply is a guard fallback
    fallback_streak: int  # guard fallbacks in a row (respond node)
    ask_streak: int  # times in a row the same slot was asked (picks the wording)
    quick_replies: list[str]  # chips under this turn's reply (area names, كاش / مقدم)
    extract_by: str  # "rules" (no LLM call) or "llm"
    node_ms: dict[str, float]  # time per node this turn, for the timing log line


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


logger = logging.getLogger(__name__)


def _serde() -> JsonPlusSerializer:
    return JsonPlusSerializer(allowed_msgpack_modules=checkpoint_types())


def _checkpointer() -> InMemorySaver:
    return InMemorySaver(serde=_serde())


def _plain_postgres_url(url: str) -> str:
    """psycopg wants postgresql://; SQLAlchemy-style URLs carry a +driver."""
    for prefix in ("postgresql+psycopg://", "postgresql+psycopg2://", "postgres://"):
        if url.startswith(prefix):
            return "postgresql://" + url[len(prefix):]
    return url


# Seconds to wait for a pooled connection (and to open the pool) before failing fast.
CHECKPOINT_POOL_TIMEOUT_S = 10.0
# setup() runs CREATE INDEX CONCURRENTLY, which waits for every open transaction in the
# database. A lock timeout turns that wait into an error instead of a hang.
_SETUP_LOCK_TIMEOUT = "15s"
_SETUP_STATEMENT_TIMEOUT = "60s"


def checkpointer_kind(database_url: str | None = None) -> str:
    """"postgres" or "memory", from AGENT_CHECKPOINTER (default: postgres with a DATABASE_URL).

    AGENT_CHECKPOINTER=memory is the quick fallback on demo day: no database for the
    graph state (it is lost on restart, nothing else changes).
    """
    url = database_url if database_url is not None else os.getenv("DATABASE_URL", "")
    choice = (os.getenv("AGENT_CHECKPOINTER") or "").strip().lower()
    if choice == "memory":
        return "memory"
    if choice not in ("", "postgres"):
        logger.warning("AGENT_CHECKPOINTER=%s is not postgres|memory: using the default", choice)
    if not (url or "").strip():
        if choice == "postgres":
            logger.warning("AGENT_CHECKPOINTER=postgres but DATABASE_URL is empty: using memory")
        return "memory"
    return "postgres"


def _setup_checkpoint_tables(conninfo: str) -> None:
    """Create/migrate the checkpoint tables on a dedicated short-lived connection.

    Run once, at startup, never inside a request: the request's own DB session holds an
    open transaction, which CREATE INDEX CONCURRENTLY waits for forever (the hang).
    """
    import psycopg
    from langgraph.checkpoint.postgres import PostgresSaver
    from psycopg.rows import dict_row

    with psycopg.connect(conninfo, autocommit=True, prepare_threshold=0, row_factory=dict_row,
                         connect_timeout=int(CHECKPOINT_POOL_TIMEOUT_S)) as conn:
        conn.execute(f"SET lock_timeout = '{_SETUP_LOCK_TIMEOUT}'")
        conn.execute(f"SET statement_timeout = '{_SETUP_STATEMENT_TIMEOUT}'")
        PostgresSaver(conn, serde=_serde()).setup()


def build_checkpointer(database_url: str | None = None) -> Any:
    """Where the agent keeps each conversation's graph state.

    Postgres (LangGraph's PostgresSaver) by default when DATABASE_URL is set, so the state
    (confirmed slots, asked slot, pending handoff) survives API restarts and Render sleeps;
    memory with AGENT_CHECKPOINTER=memory or without DATABASE_URL (tests, local fakes).
    If Postgres cannot be reached or set up in time, this logs one warning and uses
    memory: the chat keeps working instead of hanging.
    """
    url = database_url if database_url is not None else os.getenv("DATABASE_URL", "")
    if checkpointer_kind(url) == "memory":
        logger.info("agent checkpoints: memory")
        return _checkpointer()
    from langgraph.checkpoint.postgres import PostgresSaver
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool

    conninfo = _plain_postgres_url(url.strip())
    pool = None
    try:
        _setup_checkpoint_tables(conninfo)
        pool = ConnectionPool(
            conninfo=conninfo,
            min_size=1,
            max_size=5,
            # Fail fast (PoolTimeout) instead of waiting forever for a free connection.
            timeout=CHECKPOINT_POOL_TIMEOUT_S,
            # Neon closes idle connections: check each connection on checkout. Neon's
            # pooled (-pooler) host needs autocommit and no server-side prepared statements.
            check=ConnectionPool.check_connection,
            kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
            open=False,
            name="agent-checkpoints",
        )
        # Opened here, in plain sync code (no event loop involved), and waited for.
        pool.open(wait=True, timeout=CHECKPOINT_POOL_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001  any DB problem: memory, not a hang
        if pool is not None:
            pool.close()
        logger.warning("agent checkpoints: postgres unavailable (%s), using memory",
                       type(exc).__name__)
        return _checkpointer()
    logger.info("agent checkpoints: postgres")
    return PostgresSaver(pool, serde=_serde())


def _router_passthrough(state: _AgentState) -> _AgentState:
    return state


# Time per node in the running turn. A context variable holding a dict: LangGraph
# copies the context into worker threads, and the copy points at the same dict.
_TURN_TIMINGS: ContextVar[dict[str, float] | None] = ContextVar("agent_turn_timings",
                                                               default=None)


def _timed(name: str, fn: Callable[[Any], Any]) -> Callable[[Any], Any]:
    """Wrap a node: log its duration at INFO (node name and ms only, never user text)."""

    def run(state: Any) -> Any:
        start = time.perf_counter()
        try:
            return fn(state)
        finally:
            ms = (time.perf_counter() - start) * 1000
            timings = _TURN_TIMINGS.get()
            if timings is not None:
                timings[name] = timings.get(name, 0.0) + ms
            logger.info("agent node=%s ms=%.1f", name, ms)

    return run


def _before_extract(state: _AgentState) -> str:
    """Rules first, no LLM: off-topic, greetings and thanks go to scope; "يعني إيه
    المقدم؟" goes to explain. Everything else goes to extraction."""
    if classify_message(state.get("user_text")):
        return "scope"
    if explain_turn(state):
        return "explain"
    return "extract"


def _after_extract(state: _AgentState) -> str:
    """The extractor's off_topic intent ends the turn before slots or score change;
    its explain intent (a term question the rules did not catch) is answered in code."""
    if extractor_says_off_topic(state):
        return "scope"
    patch = state.get("slot_patch")
    if (isinstance(patch, SlotPatch) and patch.intent == Intent.EXPLAIN
            and not any(v is not None for name, v in patch if name != "intent")):
        return "explain"
    return "validate"


class RealAgent:
    """Agent graph using registry-backed services.

    ``checkpointer`` keeps each conversation's state between turns. The app passes
    ``build_checkpointer()`` (Postgres when DATABASE_URL is set); without one, the
    state lives in memory and is lost when the process restarts.
    """

    def __init__(self, deps: AgentDeps | None = None, checkpointer: Any | None = None) -> None:
        self.deps = deps if deps is not None else get_deps()
        workflow = StateGraph(_AgentState)
        workflow.add_node("extract", _timed("extract", extract_node))
        workflow.add_node("validate", _timed("validate", validate_node))
        workflow.add_node("score", _timed(
            "score", lambda state: score_node(state, self.deps.lead_store)))
        workflow.add_node("router", _router_passthrough)
        workflow.add_node("ask", _timed("ask", lambda state: ask_node(state, deps=self.deps)))
        workflow.add_node("match", _timed("match", lambda state: match_node(state, deps=self.deps)))
        workflow.add_node("answer", _timed(
            "answer", lambda state: answer_node(state, deps=self.deps)))
        workflow.add_node("respond", _timed(
            "respond", lambda state: respond_node(state, deps=self.deps)))
        workflow.add_node("handoff", _timed("handoff", lambda state: handoff_node(
            state, lead_store=self.deps.lead_store
        )))
        # Keep side effects in the preceding completed node. LangGraph replays an
        # interrupted node from its beginning, so this node only waits and resumes.
        workflow.add_node("handoff_wait", lambda state: handoff_interrupt_node(
            state, lead_store=self.deps.lead_store
        ))

        workflow.add_node("scope", _timed("scope", scope_node))
        workflow.add_node("explain", _timed("explain", explain_node))

        workflow.add_conditional_edges(START, _before_extract,
                                       {"scope": "scope", "explain": "explain",
                                        "extract": "extract"})
        workflow.add_conditional_edges("extract", _after_extract,
                                       {"scope": "scope", "explain": "explain",
                                        "validate": "validate"})
        workflow.add_edge("scope", END)
        workflow.add_edge("explain", END)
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
        self.checkpointer = checkpointer if checkpointer is not None else _checkpointer()
        self.graph = workflow.compile(checkpointer=self.checkpointer)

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
            "guard_fallback": False,
            "slot_patch": None,
            "changed_slots": [],
            "authorized_numbers": [],
            "answer_stats": None,
            "question": None,
            "ask_slot": None,
            "quick_replies": [],
            "extract_by": "",
            "route": "",
            "requested_listing_id": previous.get("requested_listing_id", ""),
        })
        result = self._invoke_timed(initial, config)
        return self._to_turn(result)

    def _invoke_timed(self, initial: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
        """Run the graph and log one INFO line: time per node, LLM calls, total (no text)."""
        timings: dict[str, float] = {}
        token = _TURN_TIMINGS.set(timings)
        start = time.perf_counter()
        with llm.count_calls() as calls:
            try:
                result = self.graph.invoke(initial, config)
            finally:
                _TURN_TIMINGS.reset(token)
        total_ms = (time.perf_counter() - start) * 1000
        result = dict(result)
        result["node_ms"] = {name: round(ms, 1) for name, ms in timings.items()}
        logger.info(
            "agent turn: route=%s extract=%s llm_calls=%d total_ms=%.1f nodes=%s",
            result.get("route") or "-", result.get("extract_by") or "-", calls.count,
            total_ms, ",".join(f"{n}:{ms:.0f}" for n, ms in timings.items()),
        )
        return result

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

    def release_to_ai(self, conversation_id: str) -> None:
        """Broker released the chat: the next customer turn runs the agent again.

        Without this the saved lead_state stays HUMAN_ACTIVE and run_turn keeps the AI
        silent even though the conversation row says AI_ACTIVE.
        """
        config = {"configurable": {"thread_id": conversation_id}}
        values = dict(self.graph.get_state(config).values or {})
        lead_state = values.get("lead_state")
        if not isinstance(lead_state, LeadState) or lead_state.mode == Mode.AI_ACTIVE:
            return
        self.graph.update_state(config, {
            "lead_state": lead_state.model_copy(update={"mode": Mode.AI_ACTIVE}),
            "reply_text": "",
        })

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
        turn.quick_replies = list(state.get("quick_replies") or []) or None
        turn.lead_state = lead_state
        turn.mode = lead_state.mode
        return turn
