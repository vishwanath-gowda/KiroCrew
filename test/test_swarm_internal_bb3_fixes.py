"""Fixes for the internal rebuild smoke on bb36365.

F1: after the orchestrator closed the goal itself, abandoning a step's item made
Kiro Crew's plan path close it again and send a second, misattributed wake. F2: the
own-close wake's total went stale once the quoting turn settled. Nit: a scoped
poster's capability answer listed tools to widen it with.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from test_swarm_e2e_v7_fixes import plan_env  # noqa: F401
from test_swarm_guardrails import env  # noqa: F401
from test_swarm_internal_ac4_fixes import _settle, _tick_env
from test_swarm_internal_b62_fixes import _report

from kiro_crew import swarm_files, swarm_mode


def test_a_goal_the_orchestrator_closed_is_not_closed_again_by_its_steps(
    plan_env: dict[str, Any],  # noqa: F811
) -> None:
    pe = plan_env
    routes, rt, chat = pe["routes"], pe["rt"], pe["chat"]
    steps = [{"id": "S1", "title": "a"}, {"id": "P1", "title": "person step"}]
    assert asyncio.run(routes._keep_steps(pe["state"], rt, chat, steps, None)) == ""
    asyncio.run(rt._ledger_item_seen(chat, _report("i1", "S1: a", "", "")))
    asyncio.run(rt._ledger_item_seen(chat, _report("i1", "S1: a", "done", "t1", "accepted")))
    asyncio.run(rt._ledger_item_seen(chat, _report("i2", "P1: person step", "", "")))
    pe["woke"].clear()
    # The orchestrator closes the goal; its close abandons P1's item.
    swarm_files.write_goal(str(pe["notes"].parent / "run-1"), "closed", 5.0, reason="person")
    abandoned = _report("i2", "P1: person step", "", "t2", "abandoned")
    asyncio.run(rt._ledger_item_seen(chat, abandoned))
    assert pe["closed"] == [] and pe["woke"] == []


def test_the_own_close_wake_quotes_the_total_so_far(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    rt, chat, woke = _tick_env(env, monkeypatch, "final goal total 0.2301 credits (x)")
    rt._goal_watch[chat] = 0.0
    rt.note_own_goal_close(chat)
    _settle(rt, env)
    assert len(woke) == 1 and "total so far" in woke[0]
    assert "rewritten once this turn settles" in woke[0] and "decisions.md" in woke[0]


def test_a_scoped_workers_capability_answer_has_no_widening_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew import mate_capability_catalog as catalog_mod
    from kiro_crew.agent_sdk import worker_session_spec as wss
    from kiro_crew.dashboard.handlers import worker_capabilities as wc

    spec = {"tools": ["@kirocrew-swarm-board/swarm_publish"], "mcpServers": {}}
    monkeypatch.setattr(wc, "_spec_agent", lambda name, project: name)
    monkeypatch.setattr(wss, "worker_session_spec", lambda name, runtime, project: spec)
    monkeypatch.setattr(wc, "_backend", lambda b: "")
    monkeypatch.setattr(
        catalog_mod,
        "lookup",
        lambda spec, query: {"worker_has": False, "gateway_only": ["kiro-files/comment_post"]},
    )
    monkeypatch.setattr(wc, "_own_worker_member", lambda slot, agent, kit: "")
    slot = type("S", (), {"agent": "", "project": "", "key": "root"})()
    poster = wc._answer(slot, swarm_mode.SWARM_POSTER_AGENT, "post", False)
    assert poster is not None and poster["worker_has"] and "gateway_only" not in poster
    plain = wc._answer(slot, "kirocrew-worker", "post", False)
    assert plain is not None and plain["gateway_only"] == ["kiro-files/comment_post"]
