"""The fixes for the end-user (e2e) v10 parity reports.

Opus N35: a proposal that passed while the run was on a budget hold did not end the
run. GPT M6: a poster's refused practice post passed its file bar and the goal closed.
Grok: worker_capabilities "post" missed the poster's swarm_publish. Opus N36: a hold
wake must name a passing proposal; budget changes carry an ISO time. GPT N3: one close
line per goal.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from test_swarm_e2e_v1_fixes import _members, _usage
from test_swarm_e2e_v7_fixes import _steps, plan_env  # noqa: F401
from test_swarm_e2e_v8_fixes import _post, _two_joined
from test_swarm_guardrails import ROOT, _events, _run
from test_swarm_guardrails import env  # noqa: F401
from test_swarm_internal_b62_fixes import _report, _reported

from kiro_crew import swarm_board as sb
from kiro_crew import swarm_files, swarm_hold, swarm_mode, swarm_plan
from kiro_crew.dashboard import swarm_runtime as srt
from kiro_crew.dashboard.handlers import swarm as _routes_mod

# ── N35: a proposal that passes during a hold ends the run accepted ───────


def test_an_endorsement_that_passes_in_the_same_tick_as_a_hold_ends_the_run_accepted(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    _usage(monkeypatch)
    rt = _two_joined(env)
    k1, k2 = _members(env)
    _post("m1", "finding", finding="close", text="draft")
    p1 = _post("m1", "propose", text="done", cites={"close": 1})
    # The endorsing turn's settle brings the hold in the same second.
    sb.post(ROOT, "m2", "endorse", {"proposal": p1["proposal"]})
    sb.system(ROOT, "budget_reached")
    swarm_hold.add_reason(ROOT, swarm_hold.REASON_BUDGET, [k1, k2])
    swarm_hold.owe_turn(ROOT, k1)
    assert sb.run_state(_events()) == sb.STATE_BUDGET
    _run(rt.tick_root(ROOT))
    assert sb.run_state(_events()) == sb.STATE_ACCEPTED
    end = next(e for e in reversed(_events()) if e.get("kind") == sb.STATE_ACCEPTED)
    assert end["proposal"] == p1["proposal"]
    assert swarm_hold.record(ROOT) is None  # owed turns dropped


def test_the_endorse_write_itself_ends_a_held_run(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    _usage(monkeypatch)
    rt = _two_joined(env)
    _post("m1", "finding", finding="close", text="draft")
    p1 = _post("m1", "propose", text="done", cites={"close": 1})
    written, _ = sb.post(ROOT, "m2", "endorse", {"proposal": p1["proposal"]})
    sb.system(ROOT, "budget_reached")
    _run(rt.after_write(ROOT, written, _events()))
    assert sb.run_state(_events()) == sb.STATE_ACCEPTED


def test_a_held_run_with_nothing_passing_stays_held(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    _usage(monkeypatch)
    rt = _two_joined(env)
    _post("m1", "finding", finding="close", text="draft")
    _post("m1", "propose", text="done", cites={"close": 1})
    sb.system(ROOT, "budget_reached")
    _run(rt.tick_root(ROOT))
    assert sb.run_state(_events()) == sb.STATE_BUDGET


# ── M6: a refused post keeps its step open ────────────────────────────────


def test_a_refused_practice_post_leaves_the_step_open_and_the_goal_open(
    plan_env: dict[str, Any],  # noqa: F811
) -> None:
    pe = plan_env
    routes, rt, chat = pe["routes"], pe["rt"], pe["chat"]
    steps = [{"id": "D1", "title": "practice post"}]
    assert asyncio.run(routes._keep_steps(pe["state"], rt, chat, steps, None)) == ""
    rt.watch_ledger(chat)
    poster = SimpleNamespace(key="w-i1", agent=swarm_mode.SWARM_POSTER_AGENT, running=False)
    pe["state"].slots["w-i1"] = poster
    srt.PUBLISH_OUTCOMES["w-i1"] = (
        "refused",
        "swarm_publish refused destination_not_listed: slack:CFAKE is not in "
        "notes/destinations.md",
    )
    try:
        done = _report("i1", "D1: practice post", "done", "t1")
        asyncio.run(_reported(rt, chat, done, "w-i1"))
        bar = routes.worker_output_path(pe["notes"], "D1: practice post")
        assert not bar.exists()  # the file bar does not pass
        failed = bar.with_name(bar.stem + ".failed.md")
        assert "destination_not_listed" in failed.read_text()
        d1 = _steps(pe)["D1"]
        assert d1["state"] == swarm_plan.HELD and "destination_not_listed" in d1["held_by"]
        assert "is blocked" in pe["woke"][-1]
        # The orchestrator's accept_eval fails and rejects it: still blocked, goal open.
        rejected = _report("i1", "D1: practice post", "done", "t1", "rejected")
        asyncio.run(rt._ledger_item_seen(chat, rejected))
        assert _steps(pe)["D1"]["state"] == swarm_plan.HELD
        assert not pe["closed"]
    finally:
        srt.PUBLISH_OUTCOMES.pop("w-i1", None)


def test_a_recorded_dry_run_post_passes_and_a_worker_can_report_its_own_failure(
    plan_env: dict[str, Any],  # noqa: F811
) -> None:
    pe = plan_env
    rt, chat, routes = pe["rt"], pe["chat"], pe["routes"]
    rt.watch_ledger(chat)
    pe["state"].slots["w-i1"] = SimpleNamespace(
        key="w-i1", agent=swarm_mode.SWARM_POSTER_AGENT, running=False
    )
    srt.PUBLISH_OUTCOMES["w-i1"] = ("ok", "dry-run post k1 recorded")
    try:
        asyncio.run(_reported(rt, chat, _report("i1", "D1: post", "done", "t1"), "w-i1"))
        assert "outcome: done" in routes.worker_output_path(pe["notes"], "D1: post").read_text()
    finally:
        srt.PUBLISH_OUTCOMES.pop("w-i1", None)
    worker = _report("i2", "G1: probes", "done", "t2")
    worker.artifacts = {"outcome": "failed"}
    worker.worker_session_key = "w-i2"
    assert rt.worker_failure(worker) == "the worker reported outcome failed"
    # A plain worker with no outcome is done as before (Conductor-like workers too).
    plain = _report("i3", "G2: x", "done", "t3")
    assert rt.worker_failure(plain) == ""


# ── Grok: the poster and the mail reader answer to the words they are for ─


def test_capabilities_match_the_scoped_workers_by_their_job_words(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.agent_materialization import swarm_agents
    from kiro_crew.dashboard.handlers import worker_capabilities as wc

    monkeypatch.setattr(
        swarm_agents,
        "_person_servers",
        lambda: {"aws-outlook-mcp": {"command": "o"}, "ai-community-slack-mcp": {"command": "s"}},
    )
    stock = {"prompt": "p", "mcpServers": {}}
    poster = swarm_agents.poster_config(stock)
    for word in ("post", "publish", "slack"):
        got = wc.scoped_tools_answer(swarm_mode.SWARM_POSTER_AGENT, poster, word)
        assert got["worker_has"] and "kirocrew-swarm-board/swarm_publish" in got["matches"]
    reader = swarm_agents.mail_reader_config(stock)
    for word in ("mail", "search", "inbox"):
        got = wc.scoped_tools_answer(swarm_mode.SWARM_MAIL_READER_AGENT, reader, word)
        assert got["worker_has"], word
    assert not wc.scoped_tools_answer(swarm_mode.SWARM_POSTER_AGENT, poster, "inbox")["worker_has"]


# ── N36 / N3 ──────────────────────────────────────────────────────────────


def test_the_hold_figures_name_a_passing_proposal(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    _usage(monkeypatch)
    rt = _two_joined(env)
    _post("m1", "finding", finding="close", text="draft")
    p1 = _post("m1", "propose", text="done", cites={"close": 1})
    _post("m2", "endorse", proposal=p1["proposal"])
    rt.budgets.setdefault(ROOT, srt._Budget(sb.brief_of(_events()) or {}))
    text = rt._hold_figures(ROOT, _events(), rt.budgets[ROOT])
    assert f"proposal {p1['proposal']} meets the completion rule" in text


def test_a_second_close_of_a_closed_goal_writes_no_second_line(
    plan_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from kiro_crew.dashboard.handlers import swarm as routes
    from kiro_crew.dashboard.handlers import work_ledger as ledger_routes

    pe = plan_env
    monkeypatch.setattr(ledger_routes, "has_own_ledger", lambda key: False)

    async def total(*a: Any, **k: Any) -> str:
        return ""

    monkeypatch.setattr(routes, "note_final_goal_total", total)
    files = str(pe["notes"].parent / "run-1")
    swarm_files.write_goal(files, "open", 1.0)
    real = _real_close()
    asyncio.run(real(pe["state"], pe["rt"], pe["chat"], "every plan step settled"))
    asyncio.run(real(pe["state"], pe["rt"], pe["chat"], "the person said done"))
    lines = [n for n in pe["noted"] if n.startswith("goal closed")]
    assert len(lines) == 1 and "every plan step settled" in lines[0]


def _real_close() -> Any:
    import importlib

    mod = importlib.import_module("kiro_crew.dashboard.handlers.swarm")
    return _ORIGINAL_CLOSE.get("f") or mod.close_goal


_ORIGINAL_CLOSE: dict[str, Any] = {"f": _routes_mod.close_goal}
