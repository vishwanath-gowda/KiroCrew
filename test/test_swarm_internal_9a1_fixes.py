"""Fixes for the internal rebuild smoke on 9a118d6.

F1: when the last step's worker reported done, the goal closed before the step's
acceptance check ran, abandoned its item and flipped the step to skipped. A step now
settles on its item's acceptance. F2: an orchestrator steer just after Kiro Crew's
fallback is recorded as a duplicate. F3: plan steps belong to one goal. And the
orchestrator reads its own worker's messages with no card.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
from test_swarm_e2e_v7_fixes import FALLBACK, _steps, plan_env  # noqa: F401
from test_swarm_guardrails import env  # noqa: F401
from test_swarm_internal_b62_fixes import _report, _reported

from kiro_crew import swarm_files, swarm_mode, swarm_plan


def test_the_goal_waits_for_the_last_steps_acceptance_check(
    plan_env: dict[str, Any],  # noqa: F811
) -> None:
    pe = plan_env
    routes, rt, chat = pe["routes"], pe["rt"], pe["chat"]
    steps = [{"id": "S1", "title": "count files"}, {"id": "S2", "title": "model id"}]
    assert asyncio.run(routes._keep_steps(pe["state"], rt, chat, steps, None)) == ""
    rt.watch_ledger(chat)
    for item, title in (("i1", "S1: count files"), ("i2", "S2: model id")):
        asyncio.run(rt._ledger_item_seen(chat, _report(item, title, "", "")))
    asyncio.run(rt._ledger_item_seen(chat, _report("i1", "S1: c", "done", "t1", "accepted")))
    # The race: the last worker reports done; accept_eval runs about 2 s later.
    asyncio.run(_reported(rt, chat, _report("i2", "S2: model id", "done", "t2"), "w-i2"))
    assert not pe["closed"], "the goal closed before the last step's check"
    assert _steps(pe)["S2"]["state"] == swarm_plan.RUNNING
    asyncio.run(rt._ledger_item_seen(chat, _report("i2", "S2: m", "done", "t2", "accepted")))
    assert pe["closed"] and "S1 done, S2 done" in pe["closed"][0]
    # A close that abandons an item later never flips a settled step.
    asyncio.run(rt._ledger_item_seen(chat, _report("i2", "S2: m", "done", "t3", "abandoned")))
    plan = swarm_plan.read(pe["notes"])
    assert [s["state"] for s in plan["steps"]] == ["done", "done"]


def test_a_rejected_item_fails_its_step(plan_env: dict[str, Any]) -> None:  # noqa: F811
    pe = plan_env
    routes, rt, chat = pe["routes"], pe["rt"], pe["chat"]
    assert (
        asyncio.run(routes._keep_steps(pe["state"], rt, chat, [{"id": "S1", "title": "a"}], None))
        == ""
    )
    asyncio.run(rt._ledger_item_seen(chat, _report("i1", "S1: a", "", "")))
    asyncio.run(rt._ledger_item_seen(chat, _report("i1", "S1: a", "done", "t1", "rejected")))
    assert _steps(pe)["S1"]["state"] == swarm_plan.FAILED
    assert pe["closed"] and "S1 failed" in pe["closed"][0]


def test_an_orchestrator_steer_after_the_fallback_is_recorded_as_a_duplicate(
    plan_env: dict[str, Any],  # noqa: F811
) -> None:
    pe = plan_env
    routes, rt, chat = pe["routes"], pe["rt"], pe["chat"]
    steps = [{"id": "S1", "title": "count files", "fallback": FALLBACK}]
    assert asyncio.run(routes._keep_steps(pe["state"], rt, chat, steps, None)) == ""
    rt.watch_ledger(chat)
    asyncio.run(_reported(rt, chat, _report("i1", "S1: count files", "question", "t1"), "w-i1"))
    assert [k for k, _ in pe["sent"]] == ["w-i1"]

    async def steer() -> None:
        rt.note_orchestrator_steer("w-i1")
        await asyncio.gather(*list(rt._report_tasks))

    asyncio.run(steer())
    applied = _steps(pe)["S1"]["fallback_applied"]
    assert applied["by"] == "Kiro Crew" and applied["duplicate_by"] == "the orchestrator"


def test_a_new_goal_starts_with_no_plan_and_the_old_one_is_archived(
    plan_env: dict[str, Any],  # noqa: F811
) -> None:
    pe = plan_env
    routes, rt, chat = pe["routes"], pe["rt"], pe["chat"]
    files = str(pe["notes"].parent / "run-1")
    assert (
        asyncio.run(routes._keep_steps(pe["state"], rt, chat, [{"id": "S1", "title": "old"}], None))
        == ""
    )
    swarm_files.write_goal(files, "closed", 1797768000.0, reason="done")
    # The closed goal's steps hold nothing back: a dispatch naming one goes.
    assert asyncio.run(routes.dispatch_plan_refusal(pe["state"], chat, "S1: again")) is None
    assert (
        asyncio.run(routes._keep_steps(pe["state"], rt, chat, [{"id": "M1", "title": "new"}], None))
        == ""
    )
    kept = list((pe["notes"] / "goals").glob("goal-closed-*/plan.json"))
    assert len(kept) == 1 and json.loads(kept[0].read_text())["steps"][0]["id"] == "S1"
    assert [s["id"] for s in swarm_plan.read(pe["notes"])["steps"]] == ["M1"]
    assert swarm_files.read_goal(files)["state"] == "open"
    # An empty list clears the plan; then nothing is gated.
    assert asyncio.run(routes._keep_steps(pe["state"], rt, chat, [], None)) == ""
    assert swarm_plan.read(pe["notes"]) == {}
    assert any("cleared" in n for n in pe["noted"])


def test_the_orchestrator_reads_its_own_workers_messages_with_no_card(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.dashboard import chat_runner as ta
    from kiro_crew.dashboard.handlers import swarm as swarm_routes

    root = SimpleNamespace(key="root")
    monkeypatch.setattr(swarm_mode, "slot_is_swarm_root", lambda slot: slot is root)
    monkeypatch.setattr(ta, "_operator_confirms_call", lambda state, event: False)
    seen: list[frozenset[str]] = []

    def own(state: Any, slot: Any, event: Any, verbs: frozenset[str]) -> bool:
        seen.append(verbs)
        return slot is root

    monkeypatch.setattr(ta, "_targets_own_child", own)
    monkeypatch.setattr(swarm_routes, "worker_bound_to_open_item", lambda chat, key: True)
    ev = SimpleNamespace(
        mcp_server_name="kirocrew-dashboard",
        tool_name="session_read_message",
        raw_tool_params={"target": "w1"},
    )
    assert ta._swarm_orchestrator_cleanup(None, root, ev)
    assert seen[-1] == frozenset({"session_read_message"})
    # Conductor mode: a chat that is no Swarm mode root keeps its card.
    assert not ta._swarm_orchestrator_cleanup(None, SimpleNamespace(key="c"), ev)
