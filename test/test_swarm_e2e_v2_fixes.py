"""The fixes for the end-user (e2e) v2 parity reports.

A run shows ``finishing`` until its spend settles, the live estimate uses the run
model's rate, the raise figure is the stop rule's own, a cleared budget stop is not
news, a start too small for one turn is refused, and the orchestrator records its
decisions.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from test_swarm_e2e_v1_fixes import _members, _usage
from test_swarm_guardrails import ROOT, _events, _run, _settle_dispatch, _start
from test_swarm_guardrails import env  # noqa: F401

from kiro_crew import swarm_board as sb
from kiro_crew import swarm_files
from kiro_crew.dashboard import swarm_runtime as srt

# ── ruling 1: terminal states wait for the final settle ───────────────────


def test_an_ended_run_shows_finishing_until_its_spend_settles(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    _usage(monkeypatch)
    _start(env, members_at_start=2, budget_credits=40)
    rt = env["rt"]
    _run(_settle_dispatch(rt))
    _run(rt.finish(ROOT, sb.STATE_STOPPED, "person", who=sb.PERSON))
    assert sb.run_state(_events()) == sb.STATE_STOPPED
    assert sb.display_state(_events()) == sb.STATE_FINISHING
    assert sb.board_view(_events(), env["clock"][0])["state"] == sb.STATE_FINISHING
    env["clock"][0] += srt.FINAL_SETTLE_DELAY_SECS + 1
    _run(rt.tick_root(ROOT))
    assert sb.display_state(_events()) == sb.STATE_STOPPED
    view = sb.board_view(_events(), env["clock"][0])
    assert view["state"] == sb.STATE_STOPPED


# ── ruling 2: the live estimate uses the run model's rate ────────────────


def test_the_prior_comes_from_the_model_table_then_the_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(srt, "_gateway_model_rate", lambda model, now: None)
    assert srt.model_rate_prior("claude-opus-4.5", 0.0) == pytest.approx(0.09)
    assert srt.model_rate_prior("claude-haiku-4.5", 0.0) == pytest.approx(0.015)
    assert srt.model_rate_prior("some-new-model", 0.0) == srt.SPEND_RATE_PRIOR
    monkeypatch.setattr(srt, "_gateway_model_rate", lambda model, now: 0.123)
    assert srt.model_rate_prior("claude-opus-4.5", 0.0) == pytest.approx(0.123)


def test_opus_like_turns_stop_before_the_budget_is_passed_by_more_than_one_turn(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    # e2e v2 (Opus N1): at the old 0.03 prior three Opus members ran 16 credits to 27.
    rate = 0.09  # what an Opus-like member turn really bills, credits a second
    monkeypatch.setattr(srt, "_gateway_model_rate", lambda model, now: None)
    rows = _usage(monkeypatch)
    _start(env, members_at_start=3, budget_credits=16, model="claude-opus-4.5")
    rt = env["rt"]
    _run(_settle_dispatch(rt))
    keys = _members(env)
    assert rt.budgets[ROOT].rate_prior == pytest.approx(rate)
    began = env["clock"][0]
    for k in keys:
        env["state"].slots[k].running = True
        _run(rt._turn_started(ROOT, k))
    for _ in range(200):
        env["clock"][0] += 5
        _run(rt.tick_root(ROOT))
        if sb.run_state(_events()) == sb.STATE_BUDGET:
            break
    assert sb.run_state(_events()) == sb.STATE_BUDGET, "the budget stop never fired"
    # The stopped turns end now and bill what they really cost.
    turn = rate * (env["clock"][0] - began + srt.CANCEL_GRACE_SECS)
    for k in keys:
        env["state"].slots[k].running = False
        rows[k] = [(env["clock"][0], turn)]
    env["clock"][0] += srt.SETTLE_EVERY_SECS + 1
    _run(rt.tick_root(ROOT))
    assert rt.budgets[ROOT].settled <= 16 + turn


# ── ruling 3: the raise figure is the stop rule's ────────────────────────


def test_a_raise_to_exactly_the_shown_figure_releases_the_hold(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from kiro_crew.dashboard.handlers import swarm as routes

    rows = _usage(monkeypatch)
    _start(env, members_at_start=2, budget_credits=10)
    rt = env["rt"]
    _run(_settle_dispatch(rt))
    keys = _members(env)
    rows[keys[0]] = [(env["clock"][0] + 1, 9.5)]
    env["clock"][0] += 2
    _run(rt.tick_root(ROOT))
    env["clock"][0] += srt.SETTLE_EVERY_SECS + 1
    _run(rt.tick_root(ROOT))
    env["clock"][0] += 1
    _run(rt.tick_root(ROOT))
    assert sb.run_state(_events()) == sb.STATE_BUDGET
    shown = routes._raise_to(rt.budget_needed(ROOT, _events()), 10)
    assert shown is not None and shown > 10
    below = _run(rt.raise_budget(ROOT, round(shown - 0.01, 2)))
    assert not below["ok"] and below["code"] == "too_small" and f"{shown:g}" in below["reason"]
    out = _run(rt.raise_budget(ROOT, shown))
    assert out["ok"], out
    assert sb.run_state(_events()) == sb.STATE_RUNNING
    _run(rt.tick_root(ROOT))  # the same figures do not fire the drain again
    assert sb.run_state(_events()) == sb.STATE_RUNNING


def test_admits_and_must_drain_use_the_same_line() -> None:
    kw = {"settled": 5.0, "in_flight": (1.0,), "reserve": 1.0, "allowance_unspent": 0.5}
    line = sb.stop_line(running=2, **kw)
    assert line == pytest.approx(5.0 + 1.0 + 2 * 1.0 + 0.5)


# ── ruling 4: a cleared budget stop is not news ──────────────────────────


def test_a_budget_stop_cleared_by_a_raise_is_not_shown_as_a_change(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    rows = _usage(monkeypatch)
    _start(env, members_at_start=2, budget_credits=10)
    rt = env["rt"]
    _run(_settle_dispatch(rt))
    keys = _members(env)
    rows[keys[0]] = [(env["clock"][0] + 1, 9.5)]
    env["clock"][0] += 2
    _run(rt.tick_root(ROOT))
    env["clock"][0] += srt.SETTLE_EVERY_SECS + 1
    _run(rt.tick_root(ROOT))
    env["clock"][0] += 1
    _run(rt.tick_root(ROOT))
    assert sb.run_state(_events()) == sb.STATE_BUDGET
    assert _run(rt.raise_budget(ROOT, 40))["ok"]
    events = _events()
    slot = next(s for s, r in sb.slots_of(events).items() if r["session"] == keys[1])
    changes = sb.changes_for(events, slot)
    reached = [e["seq"] for e in events if e.get("kind") == "budget_reached"]
    raised = [e["seq"] for e in events if e.get("kind") == "budget_raised"]
    assert reached and raised
    assert not any(c.startswith(f"#{reached[-1]} ") for c in changes), changes
    assert any(c.startswith(f"#{raised[-1]} ") for c in changes), changes
    assert "current state only" in sb.member_prompt(sb.brief_of(events) or {}, slot).lower()


# ── ruling 5: a start too small for one turn is refused ──────────────────


def test_the_smallest_budget_covers_the_reserves_and_one_turn() -> None:
    brief = sb.parse_brief({"objective": "o", "done_when": "d", "members_at_start": 2})
    floor = srt.smallest_budget(brief, 1.0, 0.05)
    reserve = sb.Reserve(
        margin=brief.margin_floor, rate=brief.rate_floor, turn_grace=srt.CANCEL_GRACE_SECS
    ).value
    assert floor >= 1.0 + 2 * reserve + 0.05 * srt.START_TURN_SECS - 1e-9
    assert srt.smallest_budget(brief, 1.0, 0.1) > floor


# ── ruling 6: no open item arms no patrol (see test_swarm_e2e_v1_fixes) ───

# ── ruling 7: decisions.md ───────────────────────────────────────────────


def test_append_decision_writes_one_dated_line(tmp_path: Path) -> None:
    root = tmp_path / "swarm-runs" / "chat" / "run-1"
    path = swarm_files.append_decision(root, "run 1: model opus;\n reason: proof")
    path2 = swarm_files.append_decision(root, "second")
    assert path == path2 and path.name == "decisions.md"
    lines = [ln for ln in path.read_text().splitlines() if "UTC" in ln and "run 1" in ln]
    assert len(lines) == 1 and "reason: proof" in lines[0]
    assert path.read_text().rstrip().endswith("second")


# ── ruling 8: the member cap ─────────────────────────────────────────────


def test_a_brief_accepts_sixty_members() -> None:
    assert sb.DEFAULT_MAX_MEMBER_CAP == 60
    brief = sb.parse_brief({"objective": "o", "done_when": "d", "member_cap": 60})
    assert brief.member_cap == 60
