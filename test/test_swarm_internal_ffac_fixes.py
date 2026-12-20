"""Fixes for the internal rebuild smoke on ffac02c.

F1: a goal with no swarm run got no final-total line, and Kiro Crew said it wrote
one; the line was also the whole chat's. Each goal now gets its own line (its spend
since it opened, the whole chat beside it). A report woke the orchestrator twice, and
its own plan change woke it. The board lists every recorded cite_read.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest
from test_swarm_e2e_v7_fixes import plan_env  # noqa: F401
from test_swarm_e2e_v8_fixes import _post, _two_joined
from test_swarm_e2e_v1_fixes import _usage
from test_swarm_guardrails import ROOT, _events
from test_swarm_guardrails import env  # noqa: F401

from kiro_crew import swarm_board as sb
from kiro_crew import swarm_files
from kiro_crew.dashboard import swarm_runtime as srt


def test_each_goal_gets_its_own_total_line_with_no_swarm_run(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path  # noqa: F811
) -> None:
    from kiro_crew.dashboard.handlers import swarm as routes
    from kiro_crew.dashboard.handlers import work_ledger as ledger_routes

    chat = sb.chat_of(ROOT)
    run_root = tmp_path / "ws" / "swarm-runs" / chat / "run-1"
    files = str(run_root)
    monkeypatch.setattr(routes, "_run_files_root", lambda state, key: files)
    monkeypatch.setattr(routes, "_workers", lambda root: [])
    monkeypatch.setattr(ledger_routes, "has_own_ledger", lambda key: False)
    rows: list[tuple[float, float]] = [(100.0, 0.6681)]

    def usage_total(key: str, since: float | None = None, **k: Any) -> float:
        return sum(c for t, c in rows if since is None or t >= since) if key == chat else 0.0

    monkeypatch.setattr(routes, "_usage_total", usage_total)
    rt = env["rt"]
    decisions = Path(files).parent / "notes" / "decisions.md"

    def finals() -> list[str]:
        return [ln for ln in decisions.read_text().splitlines() if "final goal total" in ln]

    # Goal 1: a plan-only goal (no swarm run in the chat).
    assert sb.run_states(chat) == {}
    line1 = asyncio.run(routes.note_final_goal_total(env["state"], rt, chat))
    assert "final goal total 0.6681 credits" in line1 and "since the chat's start" in line1
    assert "orchestrator 0.6681, run members 0, workers 0; whole chat 0.6681" in line1
    swarm_files.write_goal(files, "closed", 200.0, reason="done", opened=None)
    # Goal 2 in the same chat: its own figure, the whole chat beside it.
    assert swarm_files.reopen_goal_after_close(files, 300.0)
    rows.append((400.0, 0.9317))
    line2 = asyncio.run(routes.note_final_goal_total(env["state"], rt, chat))
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(300.0))
    assert "final goal total 0.9317 credits" in line2 and f"since {since}" in line2
    assert "whole chat 1.5998" in line2
    assert len(finals()) == 2 and finals()[0].endswith(line1)
    # Goal 2 closes; its line is rewritten once, goal 1's stays.
    rows.append((450.0, 0.1))
    opened = routes.goal_opened_at(files)
    swarm_files.write_goal(files, "closed", 500.0, reason="done", opened=opened)
    line3 = asyncio.run(routes.note_final_goal_total(env["state"], rt, chat))
    assert "final goal total 1.0317 credits" in line3 and f"since {since}" in line3
    assert [ln for ln in finals()] == [finals()[0], finals()[1]] and finals()[1].endswith(line3)
    assert asyncio.run(routes.note_final_goal_total(env["state"], rt, chat)) == ""


def test_the_close_message_claims_a_total_only_when_one_was_written(
    plan_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    pe = plan_env
    routes, rt, chat = pe["routes"], pe["rt"], pe["chat"]
    assert (
        asyncio.run(routes._keep_steps(pe["state"], rt, chat, [{"id": "S1", "title": "a"}], None))
        == ""
    )
    assert not pe["woke"]  # its own plan change wakes nobody
    asyncio.run(routes._keep_steps(pe["state"], rt, chat, None, {"id": "S1", "state": "done"}))
    assert "writes the goal's final total" in pe["woke"][-1] and "wrote" not in pe["woke"][-1]

    async def close(state: Any, rt_: Any, chat_: str, reason: str) -> dict[str, Any]:
        return {"total_line": "final goal total 0.5 credits (x)"}

    monkeypatch.setattr(routes, "close_goal", close)
    asyncio.run(routes._keep_steps(pe["state"], rt, chat, [{"id": "S2", "title": "b"}], None))
    asyncio.run(routes._keep_steps(pe["state"], rt, chat, None, {"id": "S2", "state": "done"}))
    assert "wrote the goal's total so far" in pe["woke"][-1] and "0.5 credits" in pe["woke"][-1]


def test_a_report_in_a_swarm_chat_skips_the_work_ledger_push_only_there(
    env: dict[str, Any],  # noqa: F811
) -> None:
    from kiro_crew import conductor_wake

    rt = env["rt"]
    monkey_rt = srt._RUNTIME
    srt._RUNTIME = rt
    try:
        rt.watch_ledger("dashboard_chat-1")
        assert conductor_wake._swarm_wakes_it("chat-1")
        assert conductor_wake._swarm_wakes_it("dashboard_chat-1")
        # Conductor mode's board keeps its push.
        assert not conductor_wake._swarm_wakes_it("dashboard_chat-2")
    finally:
        srt._RUNTIME = monkey_rt


def test_the_board_lists_cite_reads_and_missing_evidence(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    _usage(monkeypatch)
    _two_joined(env, evidence="lines")
    _post("m1", "finding", finding="rate", text="x")
    p1 = _post("m1", "propose", text="d", cites={"rate": 1}, citations=["a.md:1-5"])
    _post("m2", "endorse", proposal=p1["proposal"])
    view = sb.board_view(_events(), 1e12)
    (row,) = [p for p in view["proposals"] if p["proposal"] == p1["proposal"]]
    assert row["evidence_missing"] and row["status"] == "evidence_missing"
    _post("m2", "cite_read", proposal=p1["proposal"], path="a.md", lines="1-5")
    view = sb.board_view(_events(), 1e12)
    assert [(c["proposal"], c["path"], c["lines"]) for c in view["cite_reads"]] == [
        (p1["proposal"], "a.md", "1-5")
    ]
