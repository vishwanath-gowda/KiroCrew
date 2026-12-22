"""The fixes for the end-user (e2e) v8 parity reports.

GPT M4: a proposal passed without the exact source lines its objective required.
GPT M2 (partly): a plan restored after an early close lost its steps' fallbacks.
Opus N27: a raise or release resumed every member, and the release figure used the
fixed reserve, not what a turn costs. Opus N25/N29: a held run idled to its time
limit, and the idle reminder ignored a goal's "tell me once".
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from test_swarm_e2e_v1_fixes import _members, _usage
from test_swarm_e2e_v7_fixes import FALLBACK, _real_hold, _steps, plan_env  # noqa: F401
from test_swarm_guardrails import ROOT, _events, _join_all, _run, _settle_dispatch, _start
from test_swarm_guardrails import env  # noqa: F401
from test_swarm_internal_b62_fixes import _report, _reported

from kiro_crew import swarm_board as sb
from kiro_crew import swarm_files, swarm_hold
from kiro_crew.dashboard import swarm_runtime as srt


def _two_joined(env: dict[str, Any], **brief: Any) -> Any:  # noqa: F811
    _start(env, members_at_start=2, budget_credits=40, **brief)
    rt = env["rt"]
    _run(_settle_dispatch(rt))
    _run(_join_all(rt))
    return rt


def _post(slot: str, kind: str, **args: Any) -> dict[str, Any]:
    return sb.post(ROOT, slot, kind, args)[0]


def _status(pid: str) -> dict[str, Any]:
    return sb.evaluate_proposals(_events(), 1e12)[pid]


# ── M4: evidence lines ────────────────────────────────────────────────────


def test_a_proposal_needs_ranged_citations_read_by_another_member(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    _usage(monkeypatch)
    _two_joined(env, evidence="lines")
    _post("m1", "finding", finding="rate", text="56.10%")
    # A path with no line range is refused, naming it.
    p1 = _post("m1", "propose", text="done", cites={"rate": 1}, citations=[{"path": "a.md"}])
    _post("m2", "endorse", proposal=p1["proposal"])
    row = _status(p1["proposal"])
    assert row["status"] == "evidence_missing"
    assert row["evidence_missing"] == ["a.md has no line range"]
    assert sb.passing_proposal(_events(), 1e12) == ""
    # A range read only by its author is refused.
    p2 = _post("m1", "propose", text="done", cites={"rate": 1}, citations=["shared/a.md:12-20"])
    _post("m1", "cite_read", proposal=p2["proposal"], path="shared/a.md", lines="1-40")
    _post("m2", "endorse", proposal=p2["proposal"])
    row = _status(p2["proposal"])
    assert row["status"] == "evidence_missing"
    assert (
        "shared/a.md:12-20 was not read by a member other than its author"
        in row["evidence_missing"][0]
    )
    # Read by another member: it passes.
    _post("m2", "cite_read", proposal=p2["proposal"], path="shared/a.md", lines="10-25")
    assert _status(p2["proposal"])["status"] == "accepted"
    assert sb.passing_proposal(_events(), 1e12) == p2["proposal"]


def test_without_the_evidence_field_proposals_pass_as_before(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    _usage(monkeypatch)
    _two_joined(env)
    _post("m1", "finding", finding="rate", text="x")
    p1 = _post("m1", "propose", text="done", cites={"rate": 1})
    _post("m2", "endorse", proposal=p1["proposal"])
    assert _status(p1["proposal"])["status"] == "accepted"
    brief = sb.parse_brief({"objective": "o", "done_when": "d", "evidence": "lines"})
    assert any("Evidence:" in ln for ln in brief.text_lines())
    with pytest.raises(sb.SwarmError):
        sb.parse_brief({"objective": "o", "done_when": "d", "evidence": "some"})


def test_members_are_told_once_which_citation_is_missing(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    _usage(monkeypatch)
    rt = _two_joined(env, evidence="lines")
    _post("m1", "finding", finding="rate", text="x")
    p1 = _post("m1", "propose", text="d", cites={"rate": 1}, citations=[{"path": "a.md"}])
    _post("m2", "endorse", proposal=p1["proposal"])
    told: list[str] = []

    async def wake_all(root: str, reason: str, *, exempt: bool) -> None:
        told.append(reason)

    monkeypatch.setattr(rt, "_wake_all", wake_all)
    _run(rt._completion(ROOT, _events(), 1e12))
    _run(rt._completion(ROOT, _events(), 1e12))
    # Ids and a count only: a citation path is member text the wake formatter drops.
    assert len(told) == 1 and "proposal p1 cannot pass yet: 1 cited sources" in told[0]
    assert srt._SAFE_REASON_RE.match(told[0])
    assert sb.run_state(_events()) == sb.STATE_RUNNING


# ── M2: a restored plan keeps its fallbacks ───────────────────────────────


def test_a_plan_restored_after_an_early_close_keeps_the_step_fallback(
    plan_env: dict[str, Any],  # noqa: F811
) -> None:
    pe = plan_env
    routes, rt, chat = pe["routes"], pe["rt"], pe["chat"]
    files = str(pe["notes"].parent / "run-1")
    steps = [{"id": "M1", "title": "mail", "fallback": FALLBACK}, {"id": "P1", "title": "run"}]
    assert asyncio.run(routes._keep_steps(pe["state"], rt, chat, steps, None)) == ""
    swarm_files.write_goal(files, "closed", 1797772900.0, reason="early close")
    restored = [{"id": "M1", "title": "mail"}, {"id": "P1", "title": "run"}]
    assert asyncio.run(routes._keep_steps(pe["state"], rt, chat, restored, None)) == ""
    assert _steps(pe)["M1"]["fallback"] == FALLBACK
    rt.watch_ledger(chat)
    asyncio.run(_reported(rt, chat, _report("i1", "M1: mail", "question", "t1"), "w-i1"))
    assert [k for k, _ in pe["sent"]] == ["w-i1"] and FALLBACK in pe["sent"][0][1]
    # A new fallback replaces the stored one.
    again = [{"id": "M1", "title": "mail", "fallback": "skip it"}]
    assert asyncio.run(routes._keep_steps(pe["state"], rt, chat, again, None)) == ""
    assert _steps(pe)["M1"]["fallback"] == "skip it"


# ── N27: only members with work left go on; the figure uses real turn cost ─


def test_after_a_hold_only_members_with_work_left_go_on(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    _usage(monkeypatch)
    rt = _two_joined(env)
    k1, k2 = _members(env)
    _post("m1", "finding", finding="rate", text="x")
    p1 = _post("m1", "propose", text="done", cites={"rate": 1})
    assert rt.work_left(_events(), env["clock"][0]) == {k2}  # m2 owes the endorsement
    from kiro_crew.dashboard.handlers import crew_pause

    handed: list[str] = []

    async def hand_back(state: Any, member: str, **k: Any) -> str:
        handed.append(member)
        return "continued"

    monkeypatch.setattr(crew_pause, "_hand_back", hand_back)
    swarm_hold.add_reason(ROOT, swarm_hold.REASON_BUDGET, [k1, k2])
    for k in (k1, k2):
        swarm_hold.owe_turn(ROOT, k)
    _run(rt._lift(ROOT, swarm_hold.REASON_BUDGET))
    assert handed == [k2]
    assert not (swarm_hold.record(ROOT) or {}).get("owed")  # m1's debt is settled
    _post("m2", "challenge", proposal=p1["proposal"], text="fix the window")
    assert rt.work_left(_events(), env["clock"][0]) == {k1}  # the author answers it


def test_the_release_figure_uses_the_measured_turn_cost(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    rt, _woke, _ = _real_hold(env, monkeypatch, model="claude-opus-5.5")
    ledger = rt.budgets[ROOT]
    ledger.model = "claude-opus-5.5"
    needed = rt.budget_needed(ROOT, _events())
    srt._MODEL_TURN_COSTS.clear()
    assert rt.release_figure(ROOT, _events()) == needed  # nothing measured yet
    for i, c in enumerate((1.5463, 1.6861, 1.9885)):
        srt.record_member_turn("claude-opus-5.5", "s", f"t{i}", float(i), c, 6.0)
    cost = srt.model_turn_cost("claude-opus-5.5")
    assert cost is not None and 1.5 < cost < 2.0
    figure = rt.release_figure(ROOT, _events())
    woken = len(rt.work_left(_events(), env["clock"][0]))
    assert figure is not None and figure >= ledger.settled + cost * woken - 1e-6
    assert figure > needed


# ── N25 / N29: a held run with no raise ends; one reminder ───────────────


def test_a_held_run_with_no_raise_ends_ten_minutes_after_its_reminder(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    rt, woke, _ = _real_hold(env, monkeypatch)
    for _ in range(60):
        env["clock"][0] += 15
        _run(rt.tick_root(ROOT))
        if sb.run_state(_events()) in sb.TERMINAL_STATES:
            break
    assert sb.run_state(_events()) == sb.STATE_EXPIRED
    end = next(e for e in reversed(_events()) if e.get("kind") == sb.STATE_EXPIRED)
    assert "with no raise" in end["reason"] and "no proposal was made" in end["reason"]
    assert len([w for w in woke if "still held" in w]) == 1
    assert any(w.startswith("the run ends now as expired") for w in woke)
