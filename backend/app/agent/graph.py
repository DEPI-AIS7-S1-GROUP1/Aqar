"""Foundational LangGraph agent workflow."""

from typing import TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from app.agent.deps import AgentDeps, get_deps
from app.contracts import LeadState, Mode
from app.services.interfaces import AgentTurn


class _AgentState(TypedDict):
    """State carried through the pass-through graph nodes."""

    conversation_id: str
    user_text: str
    lead_state: LeadState
    reply_text: str
    card_listing_ids: list[str]


def _pass_through(state: _AgentState) -> _AgentState:
    """Keep the current graph state unchanged while nodes are being built."""
    return state


class RealAgent:
    """Agent skeleton backed by a checkpointed LangGraph."""

    def __init__(self, deps: AgentDeps | None = None) -> None:
        self.deps = deps if deps is not None else get_deps()
        workflow = StateGraph(_AgentState)
        workflow.add_node("initialize", _pass_through)
        workflow.add_node("process", _pass_through)
        workflow.add_node("finalize", _pass_through)
        workflow.add_edge(START, "initialize")
        workflow.add_edge("initialize", "process")
        workflow.add_edge("process", "finalize")
        workflow.add_edge("finalize", END)
        self.graph = workflow.compile(checkpointer=InMemorySaver())

    def run_turn(self, conversation_id: str, text: str) -> AgentTurn:
        """Run a turn through the pass-through graph."""
        initial_state: _AgentState = {
            "conversation_id": conversation_id,
            "user_text": text,
            "lead_state": LeadState(
                conversation_id=conversation_id,
                lead_id=f"lead_{conversation_id}",
            ),
            "reply_text": "أهلاً بيك، أقدر أساعدك في البحث عن وحدة مناسبة.",
            "card_listing_ids": [],
        }
        result = self.graph.invoke(
            initial_state,
            {"configurable": {"thread_id": conversation_id}},
        )
        return self._to_turn(result)

    def resume_after_takeover(
        self, conversation_id: str, broker_id: str
    ) -> AgentTurn:
        """Return the saved state after a takeover, or initialize an empty state."""
        del broker_id  # Reserved for the broker-resumption workflow.
        snapshot = self.graph.get_state(
            {"configurable": {"thread_id": conversation_id}}
        )
        state = snapshot.values
        if not state:
            return self.run_turn(conversation_id, "")
        return self._to_turn(state)

    @staticmethod
    def _to_turn(state: dict) -> AgentTurn:
        turn = AgentTurn()
        turn.reply_text = state["reply_text"]
        turn.card_listing_ids = list(state["card_listing_ids"])
        turn.lead_state = state["lead_state"]
        turn.mode = state["lead_state"].mode or Mode.AI_ACTIVE
        return turn
