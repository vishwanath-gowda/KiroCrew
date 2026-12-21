"""The fixes for the Opus end-user v6 report: a budget hold that releases by itself
once the stopped turns settle with room left (N22), the orchestrator's own
disclose_context skill load (N21), and approval cards named at expiry (N23)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from test_swarm_e2e_v1_fixes import _members, _usage
from test_swarm_guardrails import ROOT, _events, _run, _settle_dispatch, _start
from test_swarm_guardrails import env  # noqa: F401

from kiro_crew import swarm_board as sb
from kiro_crew import swarm_mode
from kiro_crew.dashboard import swarm_runtime as srt


class _Card:
    def __init__(self) -> None:
        self.answered = False

    def done(self) -> bool:
        return self.answered


def _record_wakes(rt: Any, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    woke: list[str] = []

    async def wake(root: str, reason: str, *, urgent: bool = False) -> None:
        woke.append(reason)

    monkeypatch.setattr(rt, "wake_facilitator", wake)
    return woke


# ── N22: the hold releases by itself when the settled spend leaves room ──


def test_run_c_releases_its_hold_without_a_raise_and_wakes_the_orchestrator(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from kiro_crew.dashboard.handlers import swarm as routes

    # Run C: 2 Opus members, budget 22, the estimate at 0.09/s held it after ~108 s;
    # the stopped turns settled at 13.31 (8.2198 + 5.0948) and it sat held 6 min.
    rows = _usage(monkeypatch)
    noted: list[str] = []

    async def note(state: Any, key: str, line: str) -> None:
        noted.append(line)

    monkeypatch.setattr(routes, "_note_decision", note)
    _start(env, members_at_start=2, budget_credits=22, model="claude-opus-5.5")
    rt = env["rt"]
    _run(_settle_dispatch(rt))
    woke = _record_wakes(rt, monkeypatch)
    keys = _members(env)
    began = env["clock"][0]
    for k in keys:
        env["state"].slots[k].running = True
        _run(rt._turn_started(ROOT, k))
    for _ in range(60):
        env["clock"][0] += 5
        _run(rt.tick_root(ROOT))
        if sb.run_state(_events()) == sb.STATE_BUDGET:
            break
    assert sb.run_state(_events()) == sb.STATE_BUDGET
    # The hold's wake waits for the stopped turns to settle (e2e v7, Opus N24).
    assert not [w for w in woke if "held at its budget" in w]
    # The stopped turns end and bill what they cost.
    secs = env["clock"][0] - began
    for k, c in zip(keys, (8.2198, 5.0948)):
        env["state"].slots[k].running = False
        rows[k] = [(env["clock"][0], c, secs)]
    # Status never shows a raise above the budget the run already has.
    env["clock"][0] += srt.SETTLE_EVERY_SECS + 1
    _run(rt.tick_root(ROOT))
    monkeypatch.setattr(routes, "_usage_total", lambda root: 0.0)
    monkeypatch.setattr(routes, "_workers", lambda root: [])
    if sb.run_state(_events()) == sb.STATE_BUDGET:
        spend = routes._view(rt, ROOT, _events())["spend"]
        assert spend["needed"] is None and spend["self_release"]["budget"] == 22
    for _ in range(10):
        env["clock"][0] += 5
        _run(rt.tick_root(ROOT))
        if sb.run_state(_events()) == sb.STATE_RUNNING:
            break
    assert sb.run_state(_events()) == sb.STATE_RUNNING, "the hold was not released"
    released = [e for e in _events() if e.get("kind") == "hold_released"]
    assert len(released) == 1 and released[0]["settled"] == pytest.approx(13.3146)
    assert not [e for e in _events() if e.get("kind") == "budget_raised"]
    assert any("hold released: settled 13.3146 of 22" in n for n in noted)
    # One wake for the whole hold, after the settle: released, with the settled spend.
    held = [w for w in woke if "held at its budget" in w or "hold is released" in w]
    assert len(held) == 1 and "released by itself" in held[0]
    assert "settled 13.3146 of 22" in held[0] and "no raise is needed" in held[0]


def test_a_hold_with_no_room_stays_and_names_the_raise(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    rows = _usage(monkeypatch)
    _start(env, members_at_start=2, budget_credits=10)
    rt = env["rt"]
    _run(_settle_dispatch(rt))
    woke = _record_wakes(rt, monkeypatch)
    k1, _ = _members(env)
    rows[k1] = [(env["clock"][0] + 1, 9.5, 60.0)]
    env["clock"][0] += srt.SETTLE_EVERY_SECS + 2
    _run(rt.tick_root(ROOT))
    _run(rt.tick_root(ROOT))
    assert sb.run_state(_events()) == sb.STATE_BUDGET
    for _ in range(10):
        env["clock"][0] += 5
        _run(rt.tick_root(ROOT))
    assert sb.run_state(_events()) == sb.STATE_BUDGET
    assert any("a raise to" in w and "releases the hold" in w for w in woke)


def test_a_models_first_rate_is_seeded_from_past_member_turns(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    rows = _usage(monkeypatch)
    _start(env, members_at_start=2, budget_credits=40, model="claude-opus-5.5")
    rt = env["rt"]
    _run(_settle_dispatch(rt))
    k1, k2 = _members(env)
    rows[k1] = [(env["clock"][0] - 300, 8.2198, 132.0)]
    rows[k2] = [(env["clock"][0] - 290, 5.0948, 82.0)]
    srt._MODEL_TURNS.clear()
    srt._SEEDED.clear()
    assert srt.model_rate("claude-opus-5.5") == pytest.approx(0.09)  # the table
    assert srt.seed_model_turns("claude-opus-5.5") == 2
    assert srt.model_rate("claude-opus-5.5") == pytest.approx(
        (8.2198 + 2 * 5.0948) / (132 + 2 * 82), rel=1e-6
    )
    assert srt.seed_model_turns("claude-opus-5.5") == 0  # once per process


# ── N21: the backend's disclose_context skill load ───────────────────────


def test_the_orchestrators_disclose_context_skill_load_needs_no_card(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.dashboard import chat_runner as ta

    root = SimpleNamespace(key="chat-1")
    monkeypatch.setattr(swarm_mode, "slot_is_swarm_root", lambda slot: slot is root)
    monkeypatch.setattr(ta, "_operator_confirms_call", lambda state, event: False)

    def ev(**params: Any) -> Any:
        return SimpleNamespace(
            mcp_server_name="", tool_name="disclose_context", raw_tool_params=params
        )

    assert ta._swarm_orchestrator_cleanup(None, root, ev(id="skill::swarm-facilitator"))
    assert not ta._swarm_orchestrator_cleanup(None, root, ev(id="skill::goal-conductor"))
    assert not ta._swarm_orchestrator_cleanup(None, root, ev(id="skill::other"))
    assert not ta._swarm_orchestrator_cleanup(None, root, ev(id="file::swarm-facilitator"))
    assert not ta._swarm_orchestrator_cleanup(
        None, SimpleNamespace(key="m1"), ev(id="skill::swarm-facilitator")
    )


# ── N23: open approval cards are named ───────────────────────────────────


def test_an_open_card_wakes_the_orchestrator_and_is_named_at_the_end(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    _usage(monkeypatch)
    _start(env, members_at_start=2, budget_credits=20)
    rt = env["rt"]
    _run(_settle_dispatch(rt))
    woke = _record_wakes(rt, monkeypatch)
    k1, _ = _members(env)
    env["state"].slots[k1].running = True
    env["state"].slots[k1]._approval_futures = {"a1": _Card()}
    env["state"]._pending_approvals = {"a1": {"tool": "cp shared/counts.md out5/counts.md"}}
    _run(rt.tick_root(ROOT))
    waits = rt.card_waits(ROOT)
    assert len(waits) == 1 and waits[0]["tool"].startswith("cp shared")
    env["clock"][0] += srt.CARD_WAKE_SECS + 1
    _run(rt.tick_root(ROOT))
    env["clock"][0] += 5
    _run(rt.tick_root(ROOT))
    card = [w for w in woke if "approval card" in w]
    assert len(card) == 1 and "cp shared/counts.md" in card[0]
    _run(rt.finish(ROOT, sb.STATE_EXPIRED, "the time limit was reached", who=sb.KIRO_CREW))
    env["clock"][0] += srt.FINAL_SETTLE_DELAY_SECS + 1
    _run(rt.tick_root(ROOT))
    end = [w for w in woke if w.startswith("the swarm run ended")]
    assert end and "Unanswered cards at the end" in end[0] and "cp shared/counts.md" in end[0]
