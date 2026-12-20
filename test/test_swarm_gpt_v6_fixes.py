"""The fixes for the GPT end-user v6 report.

M1: the orchestrator's send or steer to a worker it dispatched for an open item on its
own goal needs no card; any other send keeps it. M2: a sequential worker plan goes on
by itself: worker reports and closes wake the orchestrator, a dispatch whose card is
rejected or not answered wakes it, the plan lives in notes, and a closed goal reopens.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_swarm_guardrails import ROOT, _run, _start
from test_swarm_guardrails import env  # noqa: F401

from kiro_crew import swarm_files, swarm_mode
from kiro_crew.dashboard import swarm_runtime as srt

# ── M1 ───────────────────────────────────────────────────────────────────


def _send(target: str) -> Any:
    return SimpleNamespace(
        mcp_server_name="kirocrew-dashboard",
        tool_name="session_send",
        raw_tool_params={"target": target, "text": "narrow the query", "mode": "steer"},
    )


def test_the_orchestrators_steer_to_its_own_bound_worker_needs_no_card(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew import agent_sdk
    from kiro_crew.dashboard import chat_runner as ta
    from kiro_crew.dashboard.handlers import swarm as routes

    root = SimpleNamespace(key="chat-1")
    monkeypatch.setattr(swarm_mode, "slot_is_swarm_root", lambda slot: slot is root)
    monkeypatch.setattr(ta, "_operator_confirms_call", lambda state, event: False)
    # Identity, the exact target and the vouched creator: Conductor mode's own check.
    owned = {"chat-150-1797753856", "chat-other-own"}
    monkeypatch.setattr(
        ta, "_targets_own_child", lambda st, sl, ev, verbs: ev.raw_tool_params["target"] in owned
    )
    monkeypatch.setattr(
        agent_sdk, "mcp_call_arguments", lambda ev, server, tool: ev.raw_tool_params
    )
    bound = {"chat-150-1797753856"}
    monkeypatch.setattr(routes, "worker_bound_to_open_item", lambda chat, worker: worker in bound)
    assert ta._swarm_orchestrator_cleanup(None, root, _send("chat-150-1797753856"))
    # A session it created but no open item on its goal: the card stays.
    assert not ta._swarm_orchestrator_cleanup(None, root, _send("chat-other-own"))
    # A session it did not create (another chat): the card stays.
    assert not ta._swarm_orchestrator_cleanup(None, root, _send("chat-someone-else"))
    # Not a Swarm mode orchestrator: the card stays.
    assert not ta._swarm_orchestrator_cleanup(
        None, SimpleNamespace(key="conductor"), _send("chat-150-1797753856")
    )


def test_a_worker_is_bound_only_while_its_item_is_open(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.dashboard.handlers import swarm as routes
    from kiro_crew.dashboard.handlers import work_ledger as ledger_routes

    items = [SimpleNamespace(item_id="it_1", worker_session_key="chat-150")]
    monkeypatch.setattr(ledger_routes, "has_own_ledger", lambda key: True)
    monkeypatch.setattr(ledger_routes, "list_own_items", lambda key, **kw: list(items))
    assert routes.worker_bound_to_open_item("chat-1", "chat-150")
    assert not routes.worker_bound_to_open_item("chat-1", "chat-999")
    items.clear()
    assert not routes.worker_bound_to_open_item("chat-1", "chat-150")


# ── M2 ───────────────────────────────────────────────────────────────────


def test_a_two_worker_plan_dispatches_the_second_worker_with_no_person_message(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from kiro_crew.dashboard.handlers import work_ledger as ledger_routes

    # GPT v6: the poster was accepted, then the plain guardrail worker was never
    # dispatched. Here the orchestrator's only prompt is the gateway's wake.
    rt = env["rt"]
    _start(env, members_at_start=2, budget_credits=20)
    items: list[SimpleNamespace] = []
    monkeypatch.setattr(ledger_routes, "has_own_ledger", lambda key: True)
    monkeypatch.setattr(ledger_routes, "list_own_items", lambda key, **kw: list(items))
    plan = ["poster", "guardrail"]
    wakes: list[str] = []

    def dispatch(title: str) -> None:
        items.append(
            SimpleNamespace(
                item_id=f"it_{len(items) + 1}",
                title=title,
                state="open",
                status="",
                last_report_at="",
                summary="",
            )
        )

    async def orchestrator_turn(chat: str, reason: str, *, urgent: bool = False) -> None:
        wakes.append(reason)
        # What the skill tells it: on an accepted item, do the plan's next step.
        if "is accepted" in reason and plan:
            dispatch(plan.pop(0))

    monkeypatch.setattr(rt, "wake_orchestrator", orchestrator_turn)
    rt.watch_ledger(ROOT)
    dispatch(plan.pop(0))  # the person's goal message dispatched the first worker

    def tick() -> None:
        env["clock"][0] += srt.SETTLE_EVERY_SECS + 1
        _run(rt._ledger_tick())

    tick()
    items[0].status, items[0].last_report_at, items[0].summary = "done", "t1", "dry run posted"
    tick()
    assert any("it_1" in w and "reported done" in w for w in wakes)
    items[0].state = "accepted"
    tick()
    assert any("it_1" in w and "is accepted" in w and "next step" in w for w in wakes)
    assert [it.title for it in items] == ["poster", "guardrail"]  # no person message
    tick()
    items[1].status, items[1].last_report_at = "question", "t2"
    tick()
    assert any("it_2" in w and "reported question" in w for w in wakes)


def test_a_rejected_or_unanswered_dispatch_card_wakes_the_orchestrator(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.dashboard import chat_runner as runner

    root = SimpleNamespace(key="chat-1")
    monkeypatch.setattr(swarm_mode, "slot_is_swarm_root", lambda slot: slot is root)
    woke: list[str] = []

    async def wake(chat: str, reason: str, *, urgent: bool = False) -> None:
        woke.append(reason)

    monkeypatch.setattr(srt, "_RUNTIME", SimpleNamespace(wake_orchestrator=wake))
    dispatch = SimpleNamespace(mcp_server_name="kirocrew-dashboard", tool_name="work_dispatch")
    _run(runner._swarm_dispatch_not_done(root, dispatch, "rejected"))
    _run(runner._swarm_dispatch_not_done(root, dispatch, "timeout"))
    assert woke[0].startswith("dispatch not done: its approval card was rejected")
    assert "was not answered in time" in woke[1]
    other = SimpleNamespace(mcp_server_name="kirocrew-dashboard", tool_name="session_send")
    _run(runner._swarm_dispatch_not_done(root, other, "rejected"))
    _run(runner._swarm_dispatch_not_done(SimpleNamespace(key="x"), dispatch, "rejected"))
    assert len(woke) == 2


def test_a_wake_keeps_its_reason_instead_of_a_generic_line() -> None:
    text = srt.facilitator_wake_text(
        "the person answered request R-001: graded /tmp/labels.csv? yes; item it_2 'done'"
    )
    assert "graded /tmp/labels.csv? yes" in text and "the swarm board changed" not in text
    assert "<" not in srt.facilitator_wake_text("<script>x</script>")


def test_a_plan_is_kept_and_a_closed_goal_reopens(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path  # noqa: F811
) -> None:
    from kiro_crew.dashboard.handlers import swarm as routes

    run_root = tmp_path / "ws" / "swarm-runs" / ROOT / "run-1"
    monkeypatch.setattr(routes, "_run_files_root", lambda state, key: str(run_root))
    rt = env["rt"]
    swarm_files.write_goal(run_root, "closed", 1.0, reason="the person said done")
    view: dict[str, Any] = {}
    routes._notes_view(view, env["state"], ROOT)
    assert view["goal"]["state"] == "closed"
    _run(routes._keep_plan(env["state"], rt, ROOT, "1. guardrail worker\n2. report"))
    view = {}
    routes._notes_view(view, env["state"], ROOT)
    assert view["goal"]["state"] == "open" and view["goal"]["after_close"] == 1.0
    assert view["plan"].startswith("1. guardrail worker")
    assert (
        "a new goal starts after the closed one"
        in (run_root.parent / "notes" / "decisions.md").read_text()
    )
