"""e2e v6 (Grok N10): a worker dispatched from a Swarm mode chat never opens the
default agent.

``agent: kirocrew`` from the orchestrator opened the default agent on opus with the
whole Outlook server. Every agent but the poster and the mail reader now opens as
``kirocrew-swarm-worker`` on the chat's model, server-side; Conductor mode is unchanged.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
from chat_test_helpers import _make_state
from member_memory_helpers import make_request

from kiro_crew import swarm_mode
from kiro_crew.dashboard import create_rate_limit
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.handlers.session_control import api_session_control_create

CHAT_MODEL = "claude-haiku-5.5"


@pytest.fixture(autouse=True)
def _fresh_create_budget() -> Any:
    create_rate_limit.reset_for_tests()
    yield
    create_rate_limit.reset_for_tests()


def _agent_specs() -> None:
    """The agents a create may resolve, in the test's pinned agents folder."""
    from kiro_crew.config import paths

    agents = paths.kiro_agents_dir()
    agents.mkdir(parents=True, exist_ok=True)
    for name in ("kirocrew-worker", "kirocrew-swarm-worker", "kirocrew-conductor"):
        (agents / f"{name}.json").write_text(json.dumps({"name": name}))


def _post(state: Any, caller: Any, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    async def go() -> Any:
        return await api_session_control_create(
            make_request(
                state,
                "/api/session-control/create",
                body={"title": "worker", **body},
                internal=True,
                session=slot_history_key(caller),
            )
        )

    response = asyncio.run(go())
    return response.status, json.loads(response.text)


@pytest.fixture
def swarm_chat(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    from kiro_crew.dashboard.handlers import swarm as routes

    state = _make_state(tmp_path)
    _agent_specs()
    caller = state.get_or_create_slot("chat-1")
    caller.model = CHAT_MODEL
    seen: list[str] = []

    def root_of(st: Any, key: str) -> Any:
        seen.append(key)
        return caller if str(key).removeprefix("dashboard:") == caller.key else None

    monkeypatch.setattr(swarm_mode, "swarm_root_of", root_of)
    noted: list[str] = []

    async def note(st: Any, key: str, line: str) -> None:
        noted.append(line)

    monkeypatch.setattr(routes, "_note_decision", note)
    return SimpleNamespace(state=state, caller=caller, noted=noted, seen=seen)


@pytest.mark.parametrize("body", [{"agent": "kirocrew"}, {}], ids=["agent-kirocrew", "omitted"])
def test_a_swarm_dispatch_opens_the_swarm_worker_on_the_chats_model(
    swarm_chat: Any, body: dict[str, Any]
) -> None:
    from kiro_crew.agent_materialization import swarm_agents

    status, payload = _post(swarm_chat.state, swarm_chat.caller, body)
    assert status == 200, payload
    child = swarm_chat.state.get_slot(payload["target"])
    assert child.agent == swarm_mode.SWARM_WORKER_AGENT
    assert child.model == CHAT_MODEL
    assert swarm_chat.noted == [
        f"{swarm_mode.SWARM_WORKER_AGENT} opens on {CHAT_MODEL}, the chat's model"
    ]
    # The spec it opens on carries no mail server, whatever the person turned on
    # (test_swarm_mail_scope builds it from a stock worker that has Outlook).
    assert swarm_agents.is_mail_server("aws-outlook-mcp")


def test_every_other_agent_name_from_a_swarm_chat_is_the_swarm_worker() -> None:
    state = SimpleNamespace()
    root = object()
    orig = swarm_mode.swarm_chat_of_caller
    try:
        swarm_mode.swarm_chat_of_caller = lambda st, key: root if key == "chat-1" else None  # type: ignore[assignment]
        for name in ("kirocrew", "kirocrew-worker", "kirocrew-conductor", "", "anything"):
            assert swarm_mode.worker_agent_for(state, "chat-1", name, "") == (
                swarm_mode.SWARM_WORKER_AGENT,
                "template",
            )
        for scoped in sorted(swarm_mode.SWARM_SCOPED_WORKERS):
            assert swarm_mode.worker_agent_for(state, "chat-1", scoped, "") == (scoped, "template")
        # Conductor mode and every other caller: unchanged.
        for name in ("kirocrew-worker", "kirocrew-conductor", "kirocrew", ""):
            assert swarm_mode.worker_agent_for(state, "conductor-chat", name, "") == (name, "")
    finally:
        swarm_mode.swarm_chat_of_caller = orig  # type: ignore[assignment]


@pytest.mark.parametrize("agent", ["kirocrew-worker", "kirocrew-conductor"])
def test_a_conductor_chat_still_opens_the_agent_it_names(tmp_path: Any, agent: str) -> None:
    state = _make_state(tmp_path)
    _agent_specs()
    caller = state.get_or_create_slot("conductor-1")
    status, payload = _post(state, caller, {"agent": agent, "agent_kind": "template"})
    assert status == 200, payload
    assert state.get_slot(payload["target"]).agent == agent
