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


def _usage(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[tuple[float, ...]]]:
    """Fake usage log: ``rows[key] = [(epoch, credits[, turn secs]), ...]`` (one row per
    ended turn; the turn seconds become the row's ``duration_ms``)."""
    from kiro_crew.dashboard.handlers import usage_spend

    srt._MODEL_TURNS.clear()
    srt._MODEL_TURN_COSTS.clear()
    rows: dict[str, list[tuple[float, ...]]] = {}

    def slot_turn_usage(key: str, days: float = 1.0, **k: Any) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for row in rows.get(key, []):
            item: dict[str, Any] = {
                "ts": datetime.fromtimestamp(row[0], timezone.utc).isoformat(),
                "credits": row[1],
            }
            if len(row) > 2:
                item["duration_ms"] = row[2] * 1000.0
            out.append(item)
        return out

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
    env["clock"][0] += 150
    _run(rt.tick_root(ROOT))
    env["state"].slots[k1].running = False
    rows[k1] = [(env["clock"][0], 11.25, 150.0)]  # 11.25 credits over 150 s
    _run(rt.tick_root(ROOT))
    env["clock"][0] += srt.SETTLE_EVERY_SECS + 1
    _run(rt.tick_root(ROOT))
    ledger = rt.budgets[ROOT]
    assert ledger.settled == pytest.approx(11.25)
    assert ledger.spend_rate() == pytest.approx(0.075, rel=0.2)
    # The live spend is on the board while the run runs, not only at its end.
    live = [e for e in _events() if e.get("kind") == "spend" and not e.get("final")]
    assert live and live[-1]["settled"] == pytest.approx(11.25)
    assert sb.manifest(ROOT, _events())["spend"]["settled"] == pytest.approx(11.25)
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
    rows[keys[0]] = [(env["clock"][0] + 1, 9.5)]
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


# ── ruling 4: a standing goal keeps Conductor mode's patrol ──────────────


def test_a_chat_with_a_ledger_goal_gets_the_conductor_patrol(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew import conductor_patrol
    from kiro_crew.dashboard.handlers import swarm as routes
    from kiro_crew.dashboard.handlers import work_ledger as ledger_routes

    calls: list[tuple[str, str]] = []

    async def ensure(state: Any, key: str, **kw: Any) -> tuple[str, str]:
        calls.append((key, kw.get("source", "")))
        return conductor_patrol.ARMED, conductor_patrol.REASON_NO_LOOP

    monkeypatch.setattr(conductor_patrol, "ensure_patrol", ensure)
    monkeypatch.setattr(ledger_routes, "has_own_ledger", lambda key: False)
    assert _run(routes.arm_goal_patrol(None, sb.board_key(ROOT, 2), "swarm-start")) == "no-ledger"
    assert calls == []
    monkeypatch.setattr(ledger_routes, "has_own_ledger", lambda key: key == ROOT)
    # e2e v2 (Grok N2): a goal with no open item arms nothing
    monkeypatch.setattr(ledger_routes, "list_own_items", lambda key, **kw: [])
    assert (
        _run(routes.arm_goal_patrol(None, sb.board_key(ROOT, 2), "swarm-start")) == "no-open-item"
    )
    assert calls == []
    monkeypatch.setattr(ledger_routes, "list_own_items", lambda key, **kw: [{"id": "it_1"}])
    out = _run(routes.arm_goal_patrol(None, sb.board_key(ROOT, 2), "swarm-start"))
    assert out.startswith(conductor_patrol.ARMED) and calls == [(ROOT, "swarm-start")]


def test_every_run_end_wakes_the_orchestrator_and_rearms_the_patrol(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from kiro_crew.dashboard.handlers import swarm as routes

    armed: list[str] = []

    async def arm(state: Any, root: str, source: str) -> str:
        armed.append(source)
        return "armed"

    monkeypatch.setattr(routes, "arm_goal_patrol", arm)
    _start(env, members_at_start=2)
    rt = env["rt"]
    _run(_settle_dispatch(rt))
    _run(rt.finish(ROOT, sb.STATE_STOPPED, "person", who=sb.PERSON))
    assert armed == []  # not until the run is settled
    env["clock"][0] += srt.FINAL_SETTLE_DELAY_SECS + 1
    _run(rt.tick_root(ROOT))
    assert armed == ["swarm-run-ended"]
    assert any("ended" in str(t) for _, t in rt.delivered) or rt._fac_pending


# ── ruling 5: the daily ceiling counts every Swarm chat on the gateway ───


def test_the_daily_ceiling_counts_every_swarm_chat_and_its_workers(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from kiro_crew.dashboard.handlers import swarm as routes
    from kiro_crew.dashboard.handlers import work_ledger as ledger_routes

    monkeypatch.setattr(sb, "swarms_root", lambda home=None: tmp_path / "swarms")
    monkeypatch.setattr(routes, "daily_ceiling", lambda **k: 100.0)
    monkeypatch.setattr(routes, "worker_reserve", lambda **k: 10.0)
    other = "dashboard_chat-2-other"
    sb.record_brief(ROOT, sb.parse_brief({"objective": "o", "done_when": "d"}))
    sb.record_brief(other, sb.parse_brief({"objective": "o", "done_when": "d"}))
    items = {
        other: [
            SimpleNamespace(
                item_id="it_00000001", worker_session_key="w-other", retired_bindings=[]
            )
        ]
    }
    monkeypatch.setattr(
        ledger_routes, "list_own_items", lambda root, **k: items.get(sb.chat_of(root), [])
    )
    spend = {other: 60.0, "w-other": 15.0, ROOT: 5.0}
    monkeypatch.setattr(routes, "_usage_total", lambda key, *a, **k: spend.get(key, 0.0))
    # Another chat's 60, its worker's 15 and the open worker's 10 count against this one.
    assert routes.daily_spend(ROOT, fresh=True) == 80.0
    assert routes._open_workers(ROOT) == 1
    why = routes.ceiling_refusal_text(ROOT, 11.0, what="Start", reserved=0.0)
    assert "this gateway's Swarm mode chats spent 80" in why
    assert routes.ceiling_refusal_text(ROOT, 4.0, what="Start", reserved=0.0) == ""


# ── ruling 7: own-folder and shared-folder writes need no card ───────────


def test_a_members_own_and_shared_folder_writes_are_answered_without_a_card(
    env: dict[str, Any], tmp_path: Any  # noqa: F811
) -> None:
    from types import SimpleNamespace

    from kiro_crew.dashboard.chat_turn import tool_approval

    rt = env["rt"]
    b = sb.parse_brief({"objective": "o", "done_when": "d", "members_at_start": 2})
    sb.record_brief(ROOT, b)
    files = tmp_path / "runs" / "run-1"
    sb.start(ROOT, allowance=1.0, now=env["clock"][0], files=str(files))
    rt.track(ROOT)
    monkey_get = srt._RUNTIME
    srt._RUNTIME = rt
    try:
        _run(_settle_dispatch(rt))
        key = sb.slots_of(_events())["m1"]["session"]
        slot = env["state"].slots[key]
        mine = files / "members" / "m1"
        shared = files / "shared"
        for d in (mine, shared):
            d.mkdir(parents=True, exist_ok=True)

        def ev(tool: str, path: str) -> Any:
            return SimpleNamespace(tool_name=tool, raw_tool_params={"path": path})

        own = tool_approval._swarm_member_own_write
        assert own(slot, ev("fs_write", str(mine / "note.md")))
        assert own(slot, ev("fs_write", "note.md"))  # relative to its own folder
        assert own(slot, ev("str_replace", str(shared / "plan.md")))
        assert not own(slot, ev("fs_write", str(files / "members" / "m2" / "x")))
        assert not own(slot, ev("fs_write", "/tmp/elsewhere.md"))
        assert not own(slot, ev("fs_write", str(mine / ".." / ".." / "x")))
        assert not own(slot, ev("delete_file", str(mine / "note.md")))
        (mine / "out").symlink_to("/tmp")
        assert not own(slot, ev("fs_write", str(mine / "out" / "x")))
        fac = env["state"].slots[ROOT]
        assert not own(fac, ev("fs_write", str(shared / "plan.md")))  # not a member
    finally:
        srt._RUNTIME = monkey_get


# ── ruling 8: a member waiting on an approval card is shown ──────────────


def test_a_member_waiting_on_an_approval_card_shows_since_when(
    env: dict[str, Any],  # noqa: F811
) -> None:
    import asyncio

    _start(env, members_at_start=2)
    rt = env["rt"]
    _run(_settle_dispatch(rt))
    key = sb.slots_of(_events())["m1"]["session"]
    slot = env["state"].slots[key]

    async def go() -> tuple[Any, Any, Any]:
        fut = asyncio.get_running_loop().create_future()
        slot._approval_futures = {"req-7": fut}
        first = rt.approval_wait(key)
        env["clock"][0] += 60
        again = rt.approval_wait(key)
        fut.set_result("approved")
        return first, again, rt.approval_wait(key)

    first, again, after = _run(go())
    assert first["approval_id"] == "req-7" and again["since"] == first["since"]
    assert after is None


# ── ruling 9: Trust on a live run's chat comes back after a restart ──────


def test_a_live_runs_trust_is_restored_after_a_restart_and_a_loss_is_shown(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from kiro_crew.dashboard import chat_trust_restart as ctr
    from kiro_crew.dashboard.handlers import swarm as routes

    b = sb.parse_brief({"objective": "o", "done_when": "d", "members_at_start": 2})
    sb.record_brief(ROOT, b)
    sb.start(ROOT, allowance=1.0, now=env["clock"][0], extra={"posture": "trust"})
    rt = env["rt"]
    rt.track(ROOT)
    fac = env["state"].slots[ROOT]
    fac._trust = False  # the restart ended it
    restored: list[str] = []

    def restore(state: Any, slot: Any, entry: Any) -> bool:
        restored.append(entry.mode)
        slot._trust = True
        return True

    async def post(*a: Any, **k: Any) -> None:
        return None

    monkeypatch.setattr(ctr, "_restore_kept", restore)
    monkeypatch.setattr(ctr, "_post", post)
    monkeypatch.setattr(
        srt.swarm_mode,
        "autostart_posture",
        lambda st, sl: "trust" if getattr(sl, "_trust", False) else "",
    )
    _run(rt._restore_postures())
    assert restored == ["trust"] and fac._trust is True
    view = routes._view(rt, ROOT, _events())
    assert "posture_lost" not in view
    fac._trust = False  # a policy refused it, or the person turned it off
    view = routes._view(rt, ROOT, _events())
    assert view["posture_lost"] == "trust"


# ── ruling 11: the chat's operator notes ────────────────────────────────


def test_the_chat_keeps_a_run_index_and_its_note_files(
    env: dict[str, Any], tmp_path: Any  # noqa: F811
) -> None:
    import json

    from kiro_crew import swarm_files

    b = sb.parse_brief(
        {"objective": "find it", "done_when": "d", "members_at_start": 2, "name": "fl-a"}
    )
    sb.record_brief(ROOT, b)
    files = tmp_path / "swarm-runs" / "chat" / "run-1"
    files.mkdir(parents=True)
    sb.start(ROOT, allowance=1.0, now=env["clock"][0], files=str(files))
    rt = env["rt"]
    rt.track(ROOT)
    notes = swarm_files.notes_dir(files)
    _run(rt._write_manifest(ROOT))
    index = json.loads((notes / "runs.json").read_text())
    (row,) = index["runs"]
    assert row["name"] == "fl-a" and row["objective"] == "find it"
    assert row["run_json"].endswith("run-1/run.json") and row["shared"].endswith("run-1/shared")
    for name in ("decisions.md", "requests.md", "permissions.md"):
        assert (notes / name).is_file()
    (notes / "decisions.md").write_text("# Decisions\n- 2026-12-19 kept\n")
    _run(rt._write_manifest(ROOT))
    assert "kept" in (notes / "decisions.md").read_text()  # never overwritten


# ── ruling 10: the gateway's member-start admission is on every Status ───


def test_host_memory_admission_is_read_once_for_the_gateway_and_shown(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from kiro_crew.dashboard.handlers import swarm as routes

    env["memory"]["free"] = 9.5
    monkeypatch.setattr(srt.swarm_mode, "member_memory_floor_gb", lambda cfg=None: 4.0)
    _start(env, members_at_start=2)
    rt = env["rt"]
    _run(rt.tick())
    assert rt.host_memory["free_gb"] == 9.5 and rt.host_memory["floor_gb"] == 4.0
    view = routes._view(rt, ROOT, _events())
    assert view["host_memory"]["free_gb"] == 9.5 and view["host_memory"]["held_runs"] == 0
