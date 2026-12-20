"""Fixes for the internal rebuild smoke on b62cbe3.

F2: a worker's short-lived ``question`` on a step with a goal fallback was never seen
by the ledger poll, so Kiro Crew applied no fallback and the step settled ``done``.
The report itself now drives it. F3: ``swarm_status`` in a chat with no swarm run
answered "not_started" (its steps were stored, the orchestrator was told refused).
A closed goal left the mail reader's session (and its relay and Outlook server) open.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_swarm_e2e_v7_fixes import FALLBACK, _steps, plan_env  # noqa: F401
from test_swarm_guardrails import env  # noqa: F401
from test_swarm_routes import _call, _req
from test_swarm_routes import app as routes_app  # noqa: F401

from kiro_crew import session_ledger, swarm_plan


def _report(item_id: str, title: str, status: str, at: str, state: str = "open") -> Any:
    return SimpleNamespace(
        item_id=item_id,
        title=title,
        state=state,
        status=status,
        last_report_at=at,
        summary="Which folder should I count: notes or the chat root?",
    )


async def _reported(rt: Any, chat: str, it: Any, worker: str) -> None:
    rt.on_worker_report(session_ledger.ledger_key(chat), it, worker)
    await asyncio.gather(*list(rt._report_tasks))


def test_a_question_shorter_than_one_poll_gets_the_goal_fallback_from_kiro_crew(
    plan_env: dict[str, Any],  # noqa: F811
) -> None:
    pe = plan_env
    routes, rt, chat = pe["routes"], pe["rt"], pe["chat"]
    steps = [
        {"id": "S1", "title": "count files", "fallback": FALLBACK},
        {"id": "S2", "title": "model id"},
    ]
    assert asyncio.run(routes._keep_steps(pe["state"], rt, chat, steps, None)) == ""
    rt.watch_ledger(chat)

    async def flow() -> None:
        # The question and the answer that follows within seconds; no poll between.
        await _reported(rt, chat, _report("i1", "S1: count files", "question", "t1"), "w-i1")
        await _reported(rt, chat, _report("i1", "S1: count files", "progress", "t2"), "w-i1")

    asyncio.run(flow())
    steers = [t for k, t in pe["sent"] if k == "w-i1"]
    assert len(steers) == 1 and FALLBACK in steers[0]
    s1 = _steps(pe)["S1"]
    assert s1["partial"] is True and s1["fallback_applied"]["by"] == "Kiro Crew"
    assert "do not answer it again" in "".join(pe["woke"])
    # The poll later sees the same item: nothing is sent twice.
    asyncio.run(rt._ledger_item_seen(chat, _report("i1", "S1: count files", "progress", "t2")))
    assert len([t for k, t in pe["sent"] if k == "w-i1"]) == 1
    asyncio.run(_reported(rt, chat, _report("i1", "S1: count files", "done", "t3"), "w-i1"))
    seen = _report("i1", "S1: count files", "done", "t3", "accepted")
    asyncio.run(rt._ledger_item_seen(chat, seen))
    assert _steps(pe)["S1"]["state"] == swarm_plan.PARTIAL


def test_a_fallback_the_orchestrator_already_sent_is_not_sent_again_but_is_recorded(
    plan_env: dict[str, Any],  # noqa: F811
) -> None:
    pe = plan_env
    routes, rt, chat = pe["routes"], pe["rt"], pe["chat"]
    steps = [{"id": "S1", "title": "count files", "fallback": FALLBACK}]
    assert asyncio.run(routes._keep_steps(pe["state"], rt, chat, steps, None)) == ""
    rt.watch_ledger(chat)
    rt.note_orchestrator_steer("w-i1")
    asyncio.run(_reported(rt, chat, _report("i1", "S1: count files", "question", "t1"), "w-i1"))
    assert not [t for k, t in pe["sent"] if k == "w-i1"]
    s1 = _steps(pe)["S1"]
    assert s1["partial"] is True and s1["fallback_applied"]["by"] == "the orchestrator"
    asyncio.run(_reported(rt, chat, _report("i1", "S1: count files", "done", "t2"), "w-i1"))
    seen = _report("i1", "S1: count files", "done", "t2", "accepted")
    asyncio.run(rt._ledger_item_seen(chat, seen))
    assert _steps(pe)["S1"]["state"] == swarm_plan.PARTIAL


def test_a_report_on_a_conductor_board_is_left_alone(env: dict[str, Any]) -> None:  # noqa: F811
    rt = env["rt"]

    async def report() -> None:
        rt.on_worker_report("dashboard_conductor", _report("i9", "S1: x", "question", "t"), "w")

    asyncio.run(report())
    assert not rt._report_tasks and not rt._ledger_seen


# ── F3: swarm_status in a chat with no swarm run ─────────────────────────


def test_swarm_status_with_no_run_stores_steps_and_reads_the_plan(
    routes_app: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path  # noqa: F811
) -> None:
    from kiro_crew.dashboard.handlers import swarm as routes

    run_root = tmp_path / "ws" / "swarm-runs" / "root" / "run-1"
    monkeypatch.setattr(routes, "_run_files_root", lambda state, key: str(run_root))
    monkeypatch.setattr(routes, "_workers", lambda root: [])
    monkeypatch.setattr(routes, "_usage_total", lambda root: 0.0)
    steps = [{"id": "S1", "title": "count files", "fallback": FALLBACK}, {"id": "S2", "title": "b"}]
    status, body = _call(
        routes.api_swarm_facilitator,
        _req(routes_app["app"], "POST", "/f", {"op": "status", "steps": steps}),
    )
    assert status == 200, body
    assert body["ok"] is True and [s["id"] for s in body["plan_steps"]] == ["S1", "S2"]
    status, body = _call(
        routes.api_swarm_facilitator, _req(routes_app["app"], "POST", "/f", {"op": "status"})
    )
    assert status == 200 and body["exists"] is False
    assert body["plan_steps"][1]["waits_on"] == ["S1"] and "goal" in body
    # The chat's real folders, for a worker's acceptance (internal 9a118d6).
    assert body["notes_folder"] == str(run_root.parent / "notes")
    assert body["chat_runs_folder"] == str(run_root.parent)
    status, body = _call(
        routes.api_swarm_facilitator,
        _req(routes_app["app"], "POST", "/f", {"op": "status", "note": "hello"}),
    )
    assert status == 404 and body["code"] == "not_started"


# ── a closed goal closes its worker sessions ──────────────────────────────


def test_closing_the_goal_closes_every_worker_session_once_its_turn_ends(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    rt = env["rt"]
    chat = "dashboard_swarm_root"
    closed: list[str] = []

    async def close(root: str, key: str) -> bool:
        closed.append(key)
        return True

    async def total(state: Any, rt_: Any, chat_: str) -> str:
        return ""

    from kiro_crew.dashboard.handlers import swarm as routes

    monkeypatch.setattr(rt, "_close_session", close)
    monkeypatch.setattr(routes, "note_final_goal_total", total)
    reader = SimpleNamespace(key="mail-reader", running=True)
    worker = SimpleNamespace(key="w-done", running=False)
    env["state"].slots["mail-reader"] = reader
    env["state"].slots["w-done"] = worker
    env["state"].slots[chat].running = False
    rt.close_goal_workers(chat, ["mail-reader", "w-done", chat])
    asyncio.run(rt._goal_close_tick())
    assert closed == []  # the reader's turn still runs: nothing closes mid-turn
    reader.running = False
    asyncio.run(rt._goal_close_tick())
    assert sorted(closed) == ["mail-reader", "w-done"]  # never the orchestrator
    asyncio.run(rt._goal_close_tick())
    assert sorted(closed) == ["mail-reader", "w-done"]  # once


def test_close_goal_hands_every_item_worker_to_the_close(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path  # noqa: F811
) -> None:
    from kiro_crew.dashboard.handlers import swarm as routes
    from kiro_crew.dashboard.handlers import work_ledger as ledger_routes

    rt = env["rt"]
    monkeypatch.setattr(routes, "_run_files_root", lambda state, key: str(tmp_path / "r" / "run-1"))
    monkeypatch.setattr(ledger_routes, "has_own_ledger", lambda key: True)
    items = [
        SimpleNamespace(item_id="i1", worker_session_key="mail-reader", state="accepted"),
        SimpleNamespace(item_id="i2", worker_session_key="w2", state="accepted"),
    ]
    monkeypatch.setattr(
        ledger_routes, "list_own_items", lambda key, open_only=False: [] if open_only else items
    )

    async def nothing(*a: Any, **k: Any) -> Any:
        return ""

    monkeypatch.setattr(routes, "note_final_goal_total", nothing)
    monkeypatch.setattr(routes, "_note_decision", nothing)
    asyncio.run(routes.close_goal(env["state"], rt, "dashboard_swarm_root", "done"))
    assert rt._goal_close_sessions["dashboard_swarm_root"] == {"mail-reader", "w2"}
