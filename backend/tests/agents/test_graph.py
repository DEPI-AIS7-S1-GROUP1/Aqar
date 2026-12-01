from app.agent.deps import get_deps
from app.agent.graph import RealAgent
from app.contracts import LeadState, Mode
from app.services.interfaces import AgentTurn


def test_run_turn_returns_agent_turn_with_fake_services():
    get_deps.cache_clear()

    turn = RealAgent().run_turn("conversation-test", "محتاج أدور على شقة")

    assert isinstance(turn, AgentTurn)
    assert turn.reply_text
    assert turn.mode == Mode.AI_ACTIVE
    assert isinstance(turn.lead_state, LeadState)
    assert turn.lead_state.conversation_id == "conversation-test"
    assert turn.card_listing_ids == []


def test_dependencies_are_cached():
    get_deps.cache_clear()

    first = get_deps()
    second = get_deps()

    assert first is second
