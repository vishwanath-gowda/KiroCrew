"""F1 from the internal 55fba7c rebuild: member turns cut at a run's end are billed.

A member turn that kiro-cli reports no credits for (it bills at the turn's end, and a
cancelled turn reports none) writes no usage row. The run's final spend books such a
turn at its last live estimate, flagged estimated, in the run total, the chat total
and the decisions line; never 0 for a turn that ran.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_swarm_e2e_v1_fixes import _members, _usage
from test_swarm_guardrails import ROOT, _events, _run, _settle_dispatch, _start
from test_swarm_guardrails import env  # noqa: F401

from kiro_crew import swarm_board as sb
from kiro_crew.dashboard import swarm_runtime as srt


def _finals() -> list[dict[str, Any]]:
    return [e for e in _events() if e.get("kind") == "spend" and e.get("final")]


def _expire_with_two_members_running(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> tuple[dict[str, list[tuple[float, ...]]], list[str], float]:
    """The smoke: two members run about 6 minutes with credits 0, the run expires and
    drains them, and neither turn writes a usage row. Returns the rows, the members and
    the live estimate at the end."""
    from kiro_crew.dashboard.handlers import swarm as routes

    monkeypatch.setattr(routes, "_workers", lambda root: [])
    monkeypatch.setattr(routes, "_usage_total", lambda root: 0.0)
    rows = _usage(monkeypatch)
    _start(env, members_at_start=2, budget_credits=40)
    rt = env["rt"]
    _run(_settle_dispatch(rt))
    keys = _members(env)
    for k in keys:
        env["state"].slots[k].running = True  # credits stay 0 all turn
    for _ in range(36):
        env["clock"][0] += 10
        _run(rt.tick_root(ROOT))
    ledger = rt.budgets[ROOT]
    estimate = sum(ledger.in_flight[k] for k in keys)
    assert estimate > 0
    _run(rt.finish(ROOT, sb.STATE_EXPIRED, "the time limit was reached", who=sb.KIRO_CREW))
    # The end closed both drained members; neither wrote a usage row.
    assert not any(k in env["state"].slots for k in keys)
    env["clock"][0] += srt.FINAL_SETTLE_DELAY_SECS + 1
    _run(rt.tick_root(ROOT))
    return rows, keys, estimate


def test_drained_member_turns_with_no_usage_row_are_booked_at_their_estimate(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from kiro_crew.dashboard.handlers import swarm as routes

    _, _, estimate = _expire_with_two_members_running(env, monkeypatch)
    finals = _finals()
    assert len(finals) == 1
    final = finals[0]
    assert final["settled"] == pytest.approx(estimate, abs=1e-3)
    assert final["estimated"] == pytest.approx(estimate, abs=1e-3)
    assert set(final["estimated_by"]) == {"m1", "m2"}
    assert sum(final["by"].values()) == pytest.approx(estimate, abs=1e-3)
    view = sb.board_view(_events(), env["clock"][0])
    assert view["spend"]["estimated"] == pytest.approx(estimate, abs=1e-3)
    chat = routes._view(env["rt"], ROOT, _events())["chat_spend"]
    assert chat["members"] == pytest.approx(estimate, abs=1e-3)
    assert chat["estimated"] == pytest.approx(estimate, abs=1e-3)
    assert "estimated" in routes._chat_total_text(chat)


def test_a_row_that_lands_late_replaces_that_turns_estimate(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    rows, (k1, _), estimate = _expire_with_two_members_running(env, monkeypatch)
    by = _finals()[0]["estimated_by"]
    rows[k1] = [(env["clock"][0] + 5, 0.5, 300.0)]  # m1's bill arrives after all
    env["clock"][0] += srt.LATE_SETTLE_SECS + 1
    _run(env["rt"]._late_settle_tick())
    finals = _finals()
    assert len(finals) == 2 and finals[-1].get("late") is True
    assert finals[-1]["settled"] == pytest.approx(0.5 + by["m2"], abs=1e-3)
    assert finals[-1]["estimated_by"] == {"m2": by["m2"]}


def test_a_billed_turn_books_no_estimate(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    rows = _usage(monkeypatch)
    _start(env, members_at_start=2, budget_credits=40)
    rt = env["rt"]
    _run(_settle_dispatch(rt))
    k1, k2 = _members(env)
    env["state"].slots[k1].running = True
    for _ in range(6):
        env["clock"][0] += 10
        _run(rt.tick_root(ROOT))
    env["state"].slots[k1].running = False
    rows[k1] = [(env["clock"][0] + 1, 1.25, 60.0)]
    _run(rt.finish(ROOT, sb.STATE_EXPIRED, "the time limit was reached", who=sb.KIRO_CREW))
    env["clock"][0] += srt.FINAL_SETTLE_DELAY_SECS + 1
    _run(rt.tick_root(ROOT))
    final = _finals()[0]
    assert final["settled"] == pytest.approx(1.25)
    assert "estimated" not in final
