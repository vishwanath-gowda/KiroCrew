"""The Swarm mode orchestrator's own worker guide (internal 244d3fa skill-load report).

The orchestrator prompt sent it to Conductor mode's goal-conductor skill before every
dispatch, and the installer mapped that skill in: about 25K characters on every later
request, with rules for tools the orchestrator does not have. It now reads its own
skill's references/workers.md, and routes small one-deliverable asks to a worker.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import kiro_crew
from kiro_crew import swarm_mode

SKILL_DIR = Path(kiro_crew.__file__).parent / "builtin_skills" / "swarm-facilitator"


def test_swarm_orchestrator_does_not_scope_or_name_goal_conductor() -> None:
    from kiro_crew.agent_materialization import skill_resources, swarm_agents

    cfg = swarm_agents.facilitator_config()
    for uri in skill_resources.prompt_skill_uris("goal-conductor"):
        assert uri not in cfg["resources"]
    assert "goal-conductor" not in cfg["prompt"]
    assert "references/workers.md" in cfg["prompt"]
    assert "goal-conductor" not in (SKILL_DIR / "SKILL.md").read_text()
    guide = (SKILL_DIR / "references" / "workers.md").read_text()
    for must in ("work_dispatch", "accept_eval", "kirocrew-swarm-worker", "action=goal"):
        assert must in guide
    for never in ("monitor_start", "kirocrew-worker`", "kirocrew-conductor", "resource_status"):
        assert never not in guide
    # Grok N6 stays fixed: a plain ask is a dispatch, and the verb is pre-allowed.
    assert "asks for a worker, a file written or a report posted is asking you to call" in (
        cfg["prompt"]
    )
    assert "never stop because a skill did not load" in cfg["prompt"]
    assert "@kirocrew-dashboard/work_dispatch" in cfg["allowedTools"]


def test_swarm_goal_conductor_load_takes_the_normal_approval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.dashboard import chat_runner as ta

    root = SimpleNamespace(key="chat-1")
    monkeypatch.setattr(swarm_mode, "slot_is_swarm_root", lambda slot: slot is root)
    monkeypatch.setattr(ta, "_operator_confirms_call", lambda state, event: False)

    def ev(name: str) -> Any:
        return SimpleNamespace(
            mcp_server_name="", tool_name="disclose_context", raw_tool_params={"id": name}
        )

    assert ta._native_skill_load(("", "disclose_context"), ev("skill::swarm-facilitator"))
    assert not ta._native_skill_load(("", "disclose_context"), ev("skill::goal-conductor"))


def test_conductor_mode_still_maps_goal_conductor() -> None:
    from kiro_crew.agent_materialization import conductor_agents, skill_resources
    from kiro_crew.context_assembly.turn import conductor_reread_part

    uris = skill_resources.prompt_skill_uris("goal-conductor")
    src = Path(conductor_agents.__file__).read_text()
    assert "goal-conductor" in src  # the conductor installer maps it, unchanged
    assert uris
    part = conductor_reread_part(
        agent="kirocrew-conductor", mode="", session_key="dashboard:chat-1", dispatch_mounted=None
    )
    assert "goal-conductor" in part
    swarm = conductor_reread_part(
        agent="kirocrew-swarm", mode="", session_key="dashboard:chat-2", dispatch_mounted=None
    )
    assert swarm == ""


def test_the_routing_text_sends_small_asks_to_a_worker() -> None:
    from kiro_crew.agent_materialization import swarm_agents

    guide = (SKILL_DIR / "references" / "workers.md").read_text()
    skill = (SKILL_DIR / "SKILL.md").read_text()
    prompt = swarm_agents.facilitator_config()["prompt"]
    for text in (guide, skill):
        flat = " ".join(text.split())
        assert "When unsure and the ask is small, use a worker" in flat
        assert "several independent views" in flat
        assert "a single edit, a post, a mail search" in flat
        assert "one-line reason" in flat
    assert "when unsure and the ask is small, use a worker" in " ".join(prompt.split())
