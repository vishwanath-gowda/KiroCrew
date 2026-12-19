"""The fixes for the end-user (e2e) v1 parity reports.

Live spend on a backend that bills a turn only when it ends, the budget hold that
lifts on a raise, and the other parity rulings.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest
from test_swarm_guardrails import ROOT, _events, _run, _settle_dispatch, _start
from test_swarm_guardrails import env  # noqa: F401

from kiro_crew import swarm_board as sb
from kiro_crew.dashboard import swarm_runtime as srt


def _usage(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[tuple[float, float]]]:
    """Fake usage log: ``rows[key] = [(epoch, credits), ...]`` (one row per ended turn)."""
    from kiro_crew.dashboard.handlers import usage_spend

    rows: dict[str, list[tuple[float, float]]] = {}

    def slot_turn_usage(key: str, days: float = 1.0, **k: Any) -> list[dict[str, Any]]:
        return [
            {"ts": datetime.fromtimestamp(t, timezone.utc).isoformat(), "credits": c}
            for t, c in rows.get(key, [])
        ]

    monkeypatch.setattr(usage_spend, "slot_turn_usage", slot_turn_usage)
    return rows


def _members(env: dict[str, Any]) -> list[str]:  # noqa: F811
    return [r["session"] for r in sb.slots_of(_events()).values() if r["session"]]


# ── ruling 1: live spend, the budget stop and the hold ────────────────────


def test_a_turn_that_bills_only_at_its_end_is_held_at_an_estimate_and_the_stop_fires(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    # The internal build's backend reports a turn's credits only when it ends, and
    # members work in long turns: without an estimate the run read 0 spent until it
    # ended, and settled 14.98 / 10 and 21.84 / 10.
    _usage(monkeypatch)
    _start(env, members_at_start=2, budget_credits=10)
    rt = env["rt"]
    _run(_settle_dispatch(rt))
    keys = _members(env)
    for k in keys:
        env["state"].slots[k].running = True  # credits stay 0 all turn
    fired_at = None
    for step in range(60):
        env["clock"][0] += 5
        _run(rt.tick_root(ROOT))
        if sb.run_state(_events()) == sb.STATE_BUDGET:
            fired_at = step
            break
    assert fired_at is not None, "the budget stop never fired"
    ledger = rt.budgets[ROOT]
    estimate = sum(ledger.in_flight[k] for k in keys)
    # It fires near the budget, leaving room for the running turns' reserve.
    assert 10 - 2 * ledger.reserve() - 1.5 <= ledger.settled + estimate <= 10
    assert set(rt.stopped) >= set(keys)


def test_the_run_measures_its_own_rate_from_ended_turns(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    rows = _usage(monkeypatch)
    _start(env, members_at_start=2, budget_credits=1000)
    rt = env["rt"]
    _run(_settle_dispatch(rt))
    k1, k2 = _members(env)
    env["state"].slots[k1].running = True
    _run(rt.tick_root(ROOT))
    env["clock"][0] += 100
    _run(rt.tick_root(ROOT))
    env["state"].slots[k1].running = False
    rows[k1] = [(env["clock"][0], 7.5)]  # 7.5 credits over 100 s
    _run(rt.tick_root(ROOT))
    env["clock"][0] += srt.SETTLE_EVERY_SECS + 1
    _run(rt.tick_root(ROOT))
    ledger = rt.budgets[ROOT]
    assert ledger.settled == pytest.approx(7.5)
    assert ledger.spend_rate() == pytest.approx(0.075, rel=0.2)
    # The live spend is on the board while the run runs, not only at its end.
    live = [e for e in _events() if e.get("kind") == "spend" and not e.get("final")]
    assert live and live[-1]["settled"] == pytest.approx(7.5)
    assert sb.manifest(ROOT, _events())["spend"]["settled"] == pytest.approx(7.5)
    _ = k2


def test_a_new_turn_does_not_count_the_last_turns_credits(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    _usage(monkeypatch)
    _start(env, members_at_start=2, budget_credits=50)
    rt = env["rt"]
    _run(_settle_dispatch(rt))
    k1, _ = _members(env)
    stats = env["state"].providers[k1].last_prompt_stats
    env["state"].slots[k1].running = True
    stats.credits = 6.0
    _run(rt.tick_root(ROOT))
    env["state"].slots[k1].running = False
    _run(rt.tick_root(ROOT))  # the turn ended; its stats object still reads 6
    env["state"].slots[k1].running = True
    _run(rt._turn_started(ROOT, k1))
    assert rt.budgets[ROOT].in_flight[k1] < 1.0


def test_a_raise_above_what_the_stop_needs_lifts_the_hold_and_the_run_continues(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    rows = _usage(monkeypatch)
    _start(env, members_at_start=2, budget_credits=10)
    rt = env["rt"]
    _run(_settle_dispatch(rt))
    keys = _members(env)
    rows[keys[0]] = [(env["clock"][0] + 1, 9.0)]
    env["clock"][0] += 2
    _run(rt.tick_root(ROOT))
    env["clock"][0] += srt.SETTLE_EVERY_SECS + 1
    _run(rt.tick_root(ROOT))
    env["clock"][0] += 1
    _run(rt.tick_root(ROOT))  # the settled 9 reaches the stop rule
    assert sb.run_state(_events()) == sb.STATE_BUDGET
    needed = rt.budget_needed(ROOT, _events())
    assert needed is not None and needed > 9.0
    small = _run(rt.raise_budget(ROOT, needed - 0.01 if needed - 0.01 > 10 else 10.5))
    assert not small["ok"] and small["code"] == "too_small" and f"{needed:g}" in small["reason"]
    out = _run(rt.raise_budget(ROOT, 25))
    assert out["ok"]
    assert sb.run_state(_events()) == sb.STATE_RUNNING
    for k in keys:  # the released turns start again
        env["state"].slots[k].running = True
        _run(rt._turn_started(ROOT, k))
    for _ in range(3):
        env["clock"][0] += 5
        _run(rt.tick_root(ROOT))
    assert sb.run_state(_events()) == sb.STATE_RUNNING


# ── ruling 2: the facilitator starts with kirocrew-cron ──────────────────


def test_a_new_swarm_chat_lists_the_cron_wake_tools() -> None:
    """Every ``@server`` the facilitator's tools name is a server its spec defines, so
    the session-start report has no unresolved control-plane ref (the 'started
    without kirocrew-cron' notice), and kirocrew-cron serves the three wake verbs."""
    from kiro_crew.agent_materialization import swarm_agents
    from kiro_crew.dashboard.handlers.sessions_parts.tool_policy import _policy_answer

    cfg = swarm_agents.facilitator_config()
    named = {t[1:].split("/", 1)[0] for t in cfg["tools"] if t.startswith("@")}
    assert named <= set(cfg["mcpServers"]), named - set(cfg["mcpServers"])
    entry = cfg["mcpServers"]["kirocrew-cron"]
    assert "mcp-cron" in entry["args"]
    answer = _policy_answer(cfg["managedToolPolicy"], cfg, cfg["name"], None)
    assert sorted(answer["include"]["kirocrew-cron"]) == ["cron_add", "cron_list", "cron_remove"]
