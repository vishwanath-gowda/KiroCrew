"""The fixes for the end-user (e2e) v3 parity reports.

An approval wait adds no live estimate and a hold leaves its card open; one start
floor; a run's spend is its members'; the orchestrator's own cleanup asks no card;
a settled turn leaves in-flight at once; the two raise figures.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_swarm_e2e_v1_fixes import _members, _usage
from test_swarm_guardrails import ROOT, _events, _run, _settle_dispatch, _start
from test_swarm_guardrails import env  # noqa: F401

from kiro_crew import swarm_board as sb
from kiro_crew.dashboard import swarm_runtime as srt


class _Card:
    """A pending approval future: ``done()`` until the person answers."""

    def __init__(self) -> None:
        self.answered = False

    def done(self) -> bool:
        return self.answered


# ── ruling 1: an approval wait adds no estimate; a hold keeps the card ────


def test_a_member_parked_on_a_card_for_five_minutes_adds_no_estimate(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    _usage(monkeypatch)
    _start(env, members_at_start=2, budget_credits=10, model="claude-sonnet-5.5")
    rt = env["rt"]
    _run(_settle_dispatch(rt))
    keys = _members(env)
    cards = {}
    for k in keys:
        env["state"].slots[k].running = True
        _run(rt._turn_started(ROOT, k))
    env["clock"][0] += 5
    _run(rt.tick_root(ROOT))
    for k in keys:  # both members open a shell card and wait on the person
        cards[k] = _Card()
        env["state"].slots[k]._approval_futures = {f"a-{k}": cards[k]}
    _run(rt.tick_root(ROOT))
    parked = sum(rt.budgets[ROOT].in_flight.values())
    for _ in range(60):  # 5 minutes on the cards
        env["clock"][0] += 5
        _run(rt.tick_root(ROOT))
    assert sum(rt.budgets[ROOT].in_flight.values()) == pytest.approx(parked)
    assert sb.run_state(_events()) == sb.STATE_RUNNING
    # Answered: the turn's clock runs again from where it stopped.
    for k in keys:
        cards[k].answered = True
    _run(rt.tick_root(ROOT))  # the sample that sees the answer
    env["clock"][0] += 5
    _run(rt.tick_root(ROOT))
    rate = rt.budgets[ROOT].spend_rate()
    assert sum(rt.budgets[ROOT].in_flight.values()) == pytest.approx(parked + 2 * 5 * rate)


def test_a_budget_hold_leaves_a_turn_waiting_on_a_card_running(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from kiro_crew.dashboard import chat_handlers

    stopped: list[str] = []

    async def stop_slot_turn(state: Any, slot: Any, **kw: Any) -> None:
        stopped.append(slot.key)

    monkeypatch.setattr(chat_handlers, "stop_slot_turn", stop_slot_turn)
    _start(env, members_at_start=2, budget_credits=10)
    rt = env["rt"]
    _run(_settle_dispatch(rt))
    waiting, working = _members(env)
    for k in (waiting, working):
        env["state"].slots[k].running = True
    card = _Card()
    env["state"].slots[waiting]._approval_futures = {"a1": card}
    _run(srt.SwarmRuntime._drain(rt, ROOT, [waiting, working]))
    assert stopped == [working]
    card.answered = True  # answered after the hold: its turn still finishes
    _run(srt.SwarmRuntime._drain(rt, ROOT, [waiting]))
    assert stopped == [working]


# ── ruling 2: one floor for swarm_start and Start ────────────────────────


def test_swarm_start_and_start_refuse_the_same_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.dashboard.handlers import swarm as routes

    # e2e v3 (GPT N1): swarm_start took 10 credits, then Start refused below 10.03.
    rate = (10.03 - 2 * 1.3) / srt.START_TURN_SECS
    monkeypatch.setattr(srt, "model_rate_prior", lambda model, now: rate)
    rt = SimpleNamespace(clock=lambda: 0.0)
    brief = sb.parse_brief(
        {"objective": "o", "done_when": "d", "members_at_start": 2, "budget_credits": 10}
    )
    why = _run(routes.start_floor_refusal(brief, rt))
    assert "at least 10.03 now" in why
    ok = sb.parse_brief(
        {"objective": "o", "done_when": "d", "members_at_start": 2, "budget_credits": 10.03}
    )
    assert _run(routes.start_floor_refusal(ok, rt)) == ""


# ── ruling 3: a run's spend is its members'; goal totals are the chat's ──


def test_the_orchestrator_is_booked_to_the_chat_never_to_a_run(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from kiro_crew.dashboard.handlers import swarm as routes

    rows = _usage(monkeypatch)
    _start(env, members_at_start=2, budget_credits=40)
    rt = env["rt"]
    _run(_settle_dispatch(rt))
    k1, k2 = _members(env)
    now = env["clock"][0]
    rows[ROOT] = [(now + 1, 8.55)]
    rows[k1] = [(now + 2, 4.0, 60.0)]
    rows[k2] = [(now + 3, 4.45, 60.0)]
    env["state"].slots[ROOT].running = True  # the orchestrator's turn is not in-flight
    env["clock"][0] += srt.SETTLE_EVERY_SECS + 5
    _run(rt.tick_root(ROOT))
    ledger = rt.budgets[ROOT]
    assert ledger.settled == pytest.approx(8.45)
    assert ROOT not in ledger.settled_by and ROOT not in ledger.in_flight
    monkeypatch.setattr(routes, "_usage_total", lambda root: 8.55)
    monkeypatch.setattr(routes, "_workers", lambda root: [])
    view = routes._view(rt, ROOT, _events())
    assert view["spend"]["settled"] == pytest.approx(8.45)
    assert view["chat_spend"] == {
        "members": 8.45,
        "facilitator": 8.55,
        "workers": 0.0,
        "total": 17.0,
    }
    assert routes._chat_total_text(view["chat_spend"]).startswith(
        "chat total spend so far 17 credits: orchestrator 8.55, run members 8.45"
    )


# ── ruling 4: the orchestrator's own cleanup asks no card ────────────────


def test_the_orchestrators_own_cleanup_needs_no_card(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew import swarm_mode
    from kiro_crew.agent_materialization import swarm_agents
    from kiro_crew.dashboard import chat_runner as ta  # the runner is the patch surface

    for ref in ("@kirocrew-core/autonudge_stop", "@kirocrew-cron/cron_list"):
        assert ref in swarm_agents.FACILITATOR_ALLOWED
    root = SimpleNamespace(key=ROOT)
    monkeypatch.setattr(swarm_mode, "slot_is_swarm_root", lambda slot: slot is root)
    monkeypatch.setattr(ta, "_operator_confirms_call", lambda state, event: False)

    def ev(server: str, tool: str) -> Any:
        return SimpleNamespace(mcp_server_name=server, tool_name=tool)

    assert ta._swarm_orchestrator_cleanup(None, root, ev("kirocrew-core", "autonudge_stop"))
    assert ta._swarm_orchestrator_cleanup(None, root, ev("kirocrew-cron", "cron_list"))
    # Nothing else, and nobody else.
    assert not ta._swarm_orchestrator_cleanup(None, root, ev("kirocrew-cron", "cron_add"))
    assert not ta._swarm_orchestrator_cleanup(None, root, ev("kirocrew-core", "autonudge_start"))
    other = SimpleNamespace(key="dashboard_plain")
    assert not ta._swarm_orchestrator_cleanup(None, other, ev("kirocrew-core", "autonudge_stop"))
    # An operator confirm_tools pattern still asks.
    monkeypatch.setattr(ta, "_operator_confirms_call", lambda state, event: True)
    assert not ta._swarm_orchestrator_cleanup(None, root, ev("kirocrew-core", "autonudge_stop"))


# ── ruling 6: a settled turn leaves in-flight in the same pass ────────────


def test_a_settled_turn_is_not_counted_twice(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    rows = _usage(monkeypatch)
    _start(env, members_at_start=2, budget_credits=100)
    rt = env["rt"]
    _run(_settle_dispatch(rt))
    k1, _ = _members(env)
    env["state"].slots[k1].running = True
    _run(rt._turn_started(ROOT, k1))
    env["clock"][0] += 60
    _run(rt.tick_root(ROOT))
    assert rt.budgets[ROOT].in_flight[k1] > 0
    # The bill lands while the slot still reads running (one sample gap).
    rows[k1] = [(env["clock"][0], 10.04, 60.0)]
    env["clock"][0] += srt.SETTLE_EVERY_SECS + 1
    _run(rt.tick_root(ROOT))
    ledger = rt.budgets[ROOT]
    assert ledger.settled == pytest.approx(10.04)
    assert ledger.in_flight.get(k1, 0.0) < 1.5  # a new turn's first seconds at most


def test_over_is_the_settled_overshoot_once_no_turn_runs(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    rows = _usage(monkeypatch)
    _start(env, members_at_start=2, budget_credits=10)
    rt = env["rt"]
    _run(_settle_dispatch(rt))
    k1, _ = _members(env)
    rt.budgets[ROOT].over = 22.57  # a passing double count, as on the v3 panel
    rows[k1] = [(env["clock"][0] + 1, 12.0, 60.0)]
    env["clock"][0] += srt.SETTLE_EVERY_SECS + 2
    _run(rt.tick_root(ROOT))
    _run(rt.tick_root(ROOT))
    assert rt.budgets[ROOT].over == pytest.approx(2.0)


# ── ruling 7 and F11: the two raise figures, and the raise log ───────────


def test_status_shows_both_raise_figures_and_the_raise_log(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path  # noqa: F811
) -> None:
    from kiro_crew.dashboard.handlers import swarm as routes

    rows = _usage(monkeypatch)
    _start(env, members_at_start=2, budget_credits=10)
    rt = env["rt"]
    _run(_settle_dispatch(rt))
    k1, _ = _members(env)
    rows[k1] = [(env["clock"][0] + 1, 9.5, 60.0)]
    env["clock"][0] += srt.SETTLE_EVERY_SECS + 2
    _run(rt.tick_root(ROOT))
    env["clock"][0] += 1
    _run(rt.tick_root(ROOT))
    assert sb.run_state(_events()) == sb.STATE_BUDGET
    monkeypatch.setattr(routes, "_usage_total", lambda root: 0.0)
    monkeypatch.setattr(routes, "_workers", lambda root: [])
    spend = routes._view(rt, ROOT, _events())["spend"]
    one_turn = 2 * rt.budgets[ROOT].spend_rate() * srt.START_TURN_SECS
    assert spend["finish_turn"] == pytest.approx(spend["needed"] + one_turn, abs=0.02)
    assert _run(rt.raise_budget(ROOT, spend["needed"]))["ok"]
    changes = routes._view(rt, ROOT, _events())["budget_changes"]
    assert changes == [
        {
            "from": 10,
            "to": spend["needed"],
            "who": sb.PERSON,
            "at": changes[0]["at"],
            "at_utc": changes[0]["at_utc"],
        }
    ]
    assert changes[0]["at_utc"].endswith("Z")
