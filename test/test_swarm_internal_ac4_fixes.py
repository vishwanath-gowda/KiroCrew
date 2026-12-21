"""Fixes for the internal rebuild smoke on ac4bbd4.

F1: a Status-box answer did not record its source. F2: when the orchestrator closed
the goal itself, nothing woke it once the final-total line was written. The swarm
worker spec says Kiro Crew writes its file bar. swarm_status lists closed requests.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from test_swarm_e2e_v4_fixes import _notes
from test_swarm_guardrails import ROOT, _run
from test_swarm_guardrails import env  # noqa: F401
from test_swarm_routes import _call, _req
from test_swarm_routes import app  # noqa: F401,F811

from kiro_crew import swarm_board as sb
from kiro_crew import swarm_files
from kiro_crew.dashboard import swarm_runtime as srt


def test_a_status_answer_records_its_source_and_status_lists_closed_requests(
    app: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path  # noqa: F811
) -> None:
    from kiro_crew.dashboard.handlers import swarm as routes

    run_root = _notes(tmp_path)
    monkeypatch.setattr(routes, "_run_files_root", lambda state, key: str(run_root))
    monkeypatch.setattr(routes, "_workers", lambda root: [])
    monkeypatch.setattr(routes, "_usage_total", lambda root, **k: 0.0)
    swarm_files.open_request(
        str(run_root), what="Pick a colour", owner="p", due="", unblocks="C", now=1.0
    )

    async def wake(root: str, reason: str, *, urgent: bool = False) -> None:
        return None

    monkeypatch.setattr(app["rt"], "wake_facilitator", wake)
    status, body = _call(
        routes.api_chat_swarm_answer,
        _req(app["app"], "POST", "/answer", {"id": "R-001", "answer": "blue"}),
    )
    assert status == 200 and body["request"]["closed_by"] == "the person (on Status)"
    # swarm_status with no run lists it as closed, with how and by whom.
    status, body = _call(
        routes.api_swarm_facilitator, _req(app["app"], "POST", "/f", {"op": "status"})
    )
    assert status == 200, body
    (row,) = body["closed_requests"]
    assert row["id"] == "R-001" and row["state"] == "answered"
    assert row["closed_by"] == "the person (on Status)" and row["answer"] == "blue"
    assert body["requests"] == []


def _tick_env(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch, line: str) -> Any:  # noqa: F811
    from kiro_crew.dashboard.handlers import swarm as routes

    rt = env["rt"]
    chat = sb.chat_of(ROOT)
    env["state"].slots[chat].running = False
    woke: list[str] = []

    async def wake(chat_: str, reason: str, *, urgent: bool = False) -> None:
        woke.append(reason)

    async def total(state: Any, rt_: Any, chat_: str) -> str:
        return line

    monkeypatch.setattr(rt, "wake_orchestrator", wake)
    monkeypatch.setattr(routes, "note_final_goal_total", total)
    monkeypatch.setattr(routes, "current_goal_total_line", lambda state, chat_: line)
    return rt, chat, woke


def _settle(rt: Any, env: dict[str, Any]) -> None:  # noqa: F811
    _run(rt._goal_close_tick())
    env["clock"][0] += srt.GOAL_CLOSE_SETTLE_SECS + 1
    _run(rt._goal_close_tick())


def test_an_own_goal_close_wakes_the_orchestrator_once_with_the_figure(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    line = "final goal total 0.62 credits (the goal's spend, written by Kiro Crew ...)"
    rt, chat, woke = _tick_env(env, monkeypatch, line)
    rt._goal_watch[chat] = 0.0
    rt.note_own_goal_close(chat)
    _settle(rt, env)
    assert len(woke) == 1 and "final goal total 0.62 credits" in woke[0]
    # The turn that wake causes settles too: no second wake (no loop).
    env["state"].slots[chat].running = True
    _run(rt._goal_close_tick())
    env["state"].slots[chat].running = False
    _settle(rt, env)
    assert len(woke) == 1


def test_a_close_by_kiro_crew_or_any_other_settle_wakes_nobody(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    rt, chat, woke = _tick_env(env, monkeypatch, "final goal total 1 credits")
    rt._goal_watch[chat] = 0.0
    _settle(rt, env)
    assert woke == []


def test_the_swarm_worker_spec_says_kiro_crew_writes_its_file_bar(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from kiro_crew import agent as agent_mod
    from kiro_crew.agent_files import SWARM_WORKER_AGENT_FILENAME, WORKER_AGENT_FILENAME
    from kiro_crew.agent_materialization import swarm_agents

    stock = {"name": "kirocrew-worker", "prompt": "stock prompt", "mcpServers": {}}
    (tmp_path / WORKER_AGENT_FILENAME).write_text(json.dumps(stock))
    monkeypatch.setattr(agent_mod, "kiro_agents_dir_path", lambda: tmp_path)
    monkeypatch.setattr(swarm_agents, "_person_servers", lambda: {})
    swarm_agents.install_swarm_worker()
    spec = json.loads((tmp_path / SWARM_WORKER_AGENT_FILENAME).read_text())
    assert "Kiro Crew writes that file itself from your done report" in spec["prompt"]
    # Conductor mode's stock worker is untouched.
    assert json.loads((tmp_path / WORKER_AGENT_FILENAME).read_text()) == stock
