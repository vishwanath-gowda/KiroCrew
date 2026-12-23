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


def test_the_rate_is_the_model_default_until_its_member_turns_settle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(srt, "_MODEL_TURNS", {})
    assert srt.model_rate("claude-opus-4.5") >= 0.08
    assert srt.model_rate_prior("claude-haiku-4.5", 0.0) == pytest.approx(0.006)
    assert srt.model_rate("some-new-model") == srt.SPEND_RATE_PRIOR
    # Short (wake or idle) turns and turns with no credits teach nothing.
    srt.record_member_turn("claude-opus-4.5", "m1", "t0", 1.0, 0.2, 5.0)
    srt.record_member_turn("claude-opus-4.5", "m1", "t1", 2.0, 0.0, 60.0)
    assert srt.model_rate("claude-opus-4.5") == pytest.approx(0.09)
    # Settled member turns: the smoke's 5.4 credits over 72 s.
    srt.record_member_turn("claude-opus-4.5", "m1", "t2", 3.0, 5.44, 72.0)
    srt.record_member_turn("claude-opus-4.5", "m2", "t3", 4.0, 5.27, 72.0)
    srt.record_member_turn("claude-opus-4.5", "m2", "t3", 4.0, 5.27, 72.0)  # same turn again
    assert srt.model_rate("claude-opus-4.5") == pytest.approx(
        (5.44 + 2 * 5.27) / (3 * 72.0), rel=1e-6
    )
    # The newest turns weigh most, and only the last RATE_RECENT_TURNS count.
    for i in range(srt.RATE_RECENT_TURNS):
        srt.record_member_turn("claude-opus-4.5", "m3", f"u{i}", 10.0 + i, 7.2, 72.0)
    assert srt.model_rate("claude-opus-4.5") == pytest.approx(0.1)
    # The start floor reads the same rate.
    brief = sb.parse_brief(
        {"objective": "o", "done_when": "d", "members_at_start": 2, "model": "claude-opus-4.5"}
    )
    floor = srt.smallest_budget(brief, 1.0, srt.model_rate_prior(brief.model, 0.0))
    assert floor == srt.smallest_budget(brief, 1.0, 0.1)


def test_the_smokes_two_opus_members_cross_the_budget_before_their_turns_settle(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    # Swarm-host smoke on 84dd73d: two Opus members, each turn about 5.4 credits over
    # about 72 s (0.075/s), budget 10. At the gateway-wide 0.0313/s the drain line
    # peaked at 9.75 and the stop fired only on settle (12.14). The orchestrator's 1.43
    # is booked to the chat since e2e v3, so it is not in the run here.
    rows = _usage(monkeypatch)
    _start(env, members_at_start=2, budget_credits=10, model="claude-opus-4.5")
    rt = env["rt"]
    rows[ROOT] = [(env["clock"][0] + 1, 1.43)]
    _run(_settle_dispatch(rt))
    env["clock"][0] += srt.SETTLE_EVERY_SECS + 1
    _run(rt.tick_root(ROOT))
    assert rt.budgets[ROOT].settled == 0.0  # the orchestrator's row is the chat's
    keys = _members(env)
    began = env["clock"][0]
    for k in keys:
        env["state"].slots[k].running = True
        _run(rt._turn_started(ROOT, k))
    fired = None
    while env["clock"][0] - began < 72:
        env["clock"][0] += 5
        _run(rt.tick_root(ROOT))
        if sb.run_state(_events()) == sb.STATE_BUDGET:
            fired = env["clock"][0] - began
            break
    # The estimate, not the settle, crossed the budget: no member credit had landed.
    assert fired is not None and fired < 72, "the stop waited for the turns to settle"
    assert rt.budgets[ROOT].settled == 0.0
    # The turns end and bill the smoke's figures; the overshoot is under one turn.
    for k, c in zip(keys, (5.44, 5.27)):
        env["state"].slots[k].running = False
        rows[k] = [(env["clock"][0], c * fired / 72, float(fired))]
    env["clock"][0] += srt.SETTLE_EVERY_SECS + 1
    _run(rt.tick_root(ROOT))
    assert rt.budgets[ROOT].settled < 10 + 5.4
    # Those settled member turns now set the run model's rate (and the floor's).
    assert rt.budgets[ROOT].spend_rate() == pytest.approx(0.0743, rel=0.05)
    # The old gateway-wide rate would not have crossed: same line at 0.0313/s.
    line = sb.stop_line(
        settled=0.0,
        in_flight=(0.0313 * 72, 0.0313 * 72),
        reserve=rt.budgets[ROOT].reserve(),
        running=2,
        allowance_unspent=1.0,
    )
    assert line < 10


def test_opus_like_turns_stop_before_the_budget_is_passed_by_more_than_one_turn(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    # e2e v2 (Opus N1): at the old 0.03 prior three Opus members ran 16 credits to 27.
    rate = 0.09  # what an Opus-like member turn really bills, credits a second
    rows = _usage(monkeypatch)
    _start(env, members_at_start=3, budget_credits=16, model="claude-opus-4.5")
    rt = env["rt"]
    _run(_settle_dispatch(rt))
    keys = _members(env)
    assert rt.budgets[ROOT].spend_rate() == pytest.approx(rate)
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
        rows[k] = [(env["clock"][0], turn, env["clock"][0] - began)]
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
