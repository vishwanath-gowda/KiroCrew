"""The fixes for the v2 build reviews.

Placement after a restart, every close-failure path, the daily ceiling's
reservation and budget rule, the swarm worker's dropped routes, the member-cost
floor, a corrupt board in a chat with other runs, and the small hardening. The
runtime cases reuse ``test_swarm_guardrails``'s fake gateway (``env``).
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_swarm_guardrails import (  # noqa: F401
    ROOT,
    _events,
    _run,
    _settle_dispatch,
    _Slot,
    _start,
    env,
)

from kiro_crew import swarm_board as sb
from kiro_crew import swarm_files, swarm_mode
from kiro_crew.dashboard import swarm_runtime as srt
from kiro_crew.dashboard.handlers import swarm as routes


def _brief(**kw: Any) -> sb.Brief:
    return sb.parse_brief({"objective": "o", "done_when": "d", **kw})


def _start_with_files(env: dict[str, Any], tmp: Path, **brief: Any) -> None:  # noqa: F811
    b = sb.parse_brief({"objective": "o", "done_when": "d", **brief})
    sb.record_brief(ROOT, b)
    sb.start(ROOT, allowance=1.0, now=env["clock"][0], files=str(tmp / "run-1"))
    env["rt"].track(ROOT)


def _failing_close(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> dict[str, bool]:
    rt = env["rt"]
    fails = {"on": True}

    async def close(root: str, key: str) -> bool:
        if fails["on"] and key:
            return False
        if key:
            rt.closed.append(key)
            env["state"].slots.pop(key, None)
        return True

    monkeypatch.setattr(rt, "_close_session", close)
    return fails


# ── ruling 1: a restart between dispatch and placement ───────────────────


def test_a_slot_left_dispatched_is_placed_before_its_seed(
    env: dict[str, Any], tmp_path: Path  # noqa: F811
) -> None:
    rt = env["rt"]
    _start_with_files(env, tmp_path, members_at_start=2)
    # The crash window: the board says dispatched (a session bound), placement never ran.
    for sid, key in (("m1", "dashboard_member_1"), ("m2", "dashboard_member_2")):
        env["state"].slots[key] = _Slot(key, swarm_mode.SWARM_MEMBER_READ_AGENT)
        sb.transition(ROOT, sid, sb.SLOT_DISPATCHING, attempt="a")
        sb.transition(ROOT, sid, sb.SLOT_DISPATCHED, session=key, attempt="a")
    _run(_settle_dispatch(rt))
    assert set(rt.cwd) == {"dashboard_member_1", "dashboard_member_2"}
    assert {s["state"] for s in sb.slots_of(_events()).values()} == {sb.SLOT_SEEDED}


def test_a_slot_left_dispatched_whose_folder_fails_is_not_seeded(
    env: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    rt = env["rt"]

    async def no_cwd(key: str, path: str) -> bool:
        return False

    monkeypatch.setattr(rt, "_set_member_cwd", no_cwd)
    _start_with_files(env, tmp_path, members_at_start=2)
    env["state"].slots["dashboard_member_1"] = _Slot("dashboard_member_1")
    sb.transition(ROOT, "m1", sb.SLOT_DISPATCHING, attempt="a")
    sb.transition(ROOT, "m1", sb.SLOT_DISPATCHED, session="dashboard_member_1", attempt="a")
    rt.member_settle_secs = 0.0
    _run(rt._seed_one(ROOT, "m1"))
    assert not rt.delivered
    assert sb.slots_of(_events())["m1"]["state"] == sb.SLOT_PLANNED


# ── ruling 2: no board move past a failed close ──────────────────────────


def test_a_failed_close_on_placement_keeps_the_slot_bound(
    env: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    rt = env["rt"]
    fails = _failing_close(env, monkeypatch)

    async def no_cwd(key: str, path: str) -> bool:
        return False

    monkeypatch.setattr(rt, "_set_member_cwd", no_cwd)
    _start_with_files(env, tmp_path, members_at_start=2)
    _run(_settle_dispatch(rt))
    slots = sb.slots_of(_events())
    assert {s["state"] for s in slots.values()} == {sb.SLOT_DISPATCHED}
    assert all(s["session"] for s in slots.values())
    fails["on"] = False
    env["clock"][0] += srt.DISPATCH_RETRY_SECS + 1
    _run(rt._retry_retires())
    assert {s["state"] for s in sb.slots_of(_events()).values()} == {sb.SLOT_PLANNED}


def test_a_failed_close_after_seed_exhaustion_keeps_the_slot_bound(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    rt = env["rt"]
    _start(env, members_at_start=2)
    _run(_settle_dispatch(rt))
    fails = _failing_close(env, monkeypatch)
    sb.transition(ROOT, "m1", sb.SLOT_SEEDING, expect=[sb.SLOT_SEEDED])
    row = sb.slots_of(_events())["m1"]
    rt._seed_failures[(ROOT, "m1")] = srt.SEED_ATTEMPTS
    _run(rt._seed_failed(ROOT, "m1", row["session"], row))
    assert sb.slots_of(_events())["m1"]["state"] == sb.SLOT_SEEDING
    fails["on"] = False
    _run(rt._retry_retires())
    assert sb.slots_of(_events())["m1"]["state"] == sb.SLOT_PLANNED  # failed, then replaced


def test_a_failed_close_on_a_seed_turn_error_keeps_the_slot_bound(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    rt = env["rt"]
    _start(env, members_at_start=2)
    _run(_settle_dispatch(rt))
    fails = _failing_close(env, monkeypatch)
    monkeypatch.setattr(srt, "_turn_errored", lambda slot: True)
    _run(rt._watch_members(ROOT, _events()))
    assert {s["state"] for s in sb.slots_of(_events()).values()} == {sb.SLOT_SEEDED}
    fails["on"] = False
    _run(rt._retry_retires())
    assert {s["state"] for s in sb.slots_of(_events()).values()} == {sb.SLOT_PLANNED}


def test_a_failed_close_at_boot_keeps_an_interrupted_seed_bound(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    rt = env["rt"]
    _start(env, members_at_start=2)
    _run(_settle_dispatch(rt))
    sb.transition(ROOT, "m1", sb.SLOT_SEEDING, expect=[sb.SLOT_SEEDED])
    fails = _failing_close(env, monkeypatch)
    rt._roots = {ROOT}
    _run(rt.reconcile_boot())
    assert sb.slots_of(_events())["m1"]["state"] == sb.SLOT_SEEDING
    fails["on"] = False
    _run(rt._retry_retires())
    assert sb.slots_of(_events())["m1"]["state"] == sb.SLOT_PLANNED


def test_a_failed_close_of_a_checker_keeps_it_bound(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    rt = env["rt"]
    _start(env, members_at_start=2, style="research", style_reason="checked")
    _run(_settle_dispatch(rt))
    sb.append(ROOT, sb.plan_slot_event("c1", sb.ROLE_CHECKER, sb.KIRO_CREW, proposal="p1"))
    env["state"].slots["dashboard_checker"] = _Slot("dashboard_checker")
    sb.transition(ROOT, "c1", sb.SLOT_DISPATCHING, attempt="a")
    sb.transition(ROOT, "c1", sb.SLOT_DISPATCHED, session="dashboard_checker", attempt="a")
    fails = _failing_close(env, monkeypatch)
    cur = {"proposal": "p1", "verification": 1, "slot": "c1"}
    _run(rt._retire(ROOT, "c1", "dashboard_checker", [(sb.SLOT_CLOSED, {})]))
    assert sb.slots_of(_events())["c1"]["state"] == sb.SLOT_DISPATCHED
    fails["on"] = False
    _run(rt._retry_retires())
    assert sb.slots_of(_events())["c1"]["state"] == sb.SLOT_CLOSED
    _ = cur


def test_a_retiring_slot_is_not_dispatched_or_seeded_again(
    env: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    rt = env["rt"]
    _failing_close(env, monkeypatch)

    async def no_cwd(key: str, path: str) -> bool:
        return False

    monkeypatch.setattr(rt, "_set_member_cwd", no_cwd)
    _start_with_files(env, tmp_path, members_at_start=2)
    _run(_settle_dispatch(rt))
    created = len(env["created"])
    for _ in range(3):
        env["clock"][0] += srt.DISPATCH_RETRY_SECS + 1
        _run(_settle_dispatch(rt))
    assert len(env["created"]) == created and not rt.delivered


# ── ruling 3: the daily ceiling ──────────────────────────────────────────


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(sb, "swarms_root", lambda home=None: tmp_path / "swarms")
    return tmp_path


def test_live_runs_hold_their_unspent_budget(home: Path) -> None:
    rt = SimpleNamespace(budgets={})
    sb.record_brief(ROOT, _brief(budget_credits=300))
    sb.start(ROOT)
    k2 = str(sb.record_brief(ROOT, _brief(budget_credits=500), run="new")["board"])
    sb.start(k2)
    rt.budgets[k2] = SimpleNamespace(settled=120.0, in_flight={"x": 30.0})
    assert routes.live_reserve(rt, ROOT) == 300 + 350
    assert routes.live_reserve(rt, ROOT, exclude=ROOT) == 350
    sb.end_run(ROOT, sb.STATE_STOPPED, "done")
    assert routes.live_reserve(rt, ROOT) == 350


def test_admission_counts_spend_reserve_and_open_workers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(routes, "daily_ceiling", lambda **k: 1000.0)
    monkeypatch.setattr(routes, "daily_spend", lambda *a, **k: 300.0)
    monkeypatch.setattr(routes, "worker_reserve", lambda **k: 100.0)
    monkeypatch.setattr(routes, "_open_workers", lambda root: 2)
    assert routes.ceiling_refusal_text(ROOT, 400.0, what="Start", reserved=100.0) == ""
    why = routes.ceiling_refusal_text(ROOT, 401.0, what="Start", reserved=100.0)
    assert "other live runs hold 100" in why and "open workers 200" in why


def test_a_spend_read_that_fails_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*a: Any, **k: Any) -> float:
        raise OSError("usage shards unreadable")

    monkeypatch.setattr(routes, "daily_ceiling", lambda **k: 1000.0)
    monkeypatch.setattr(routes, "daily_spend", broken)
    assert "could not be read" in routes.ceiling_refusal_text(ROOT, 0.0, what="Start")


def test_a_run_with_no_budget_needs_one_while_a_ceiling_is_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(routes, "daily_ceiling", lambda **k: 1000.0)
    assert "set budget_credits" in routes.budget_required_text(_brief())
    assert routes.budget_required_text(_brief(budget_credits=10)) == ""
    monkeypatch.setattr(routes, "daily_ceiling", lambda **k: 0.0)
    assert routes.budget_required_text(_brief()) == ""


def test_admission_reads_fresh_and_a_settle_drops_the_panel_figure(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads: list[str] = []

    def usage(key: str, since: Any = None, days: float = 31.0, **k: Any) -> float:
        reads.append(key)
        return 5.0

    monkeypatch.setattr(routes, "_usage_total", usage)
    sb.record_brief(ROOT, _brief(budget_credits=10))
    assert routes.daily_spend(ROOT) == 5.0
    n = len(reads)
    assert routes.daily_spend(ROOT) == 5.0 and len(reads) == n  # the panel reuses it
    assert routes.daily_spend(ROOT, fresh=True) == 5.0 and len(reads) > n  # admission does not
    swarm_mode.invalidate_daily(ROOT)
    assert swarm_mode.daily_cached(sb.chat_of(ROOT)) is None


def test_a_redispatched_items_earlier_worker_still_counts(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import work_ledger

    item = SimpleNamespace(
        worker_session_key="w2",
        retired_bindings=[{"worker_session_key": "w1"}],
        state="open",
    )
    monkeypatch.setattr(work_ledger, "list_work_items", lambda root: [item])
    sb.record_brief(ROOT, _brief(budget_credits=10))
    keys = routes._chat_session_keys(None, ROOT)
    assert {"w1", "w2", ROOT} <= keys


# ── ruling 4: the swarm worker has no route around its comms denies ──────


def test_the_swarm_worker_spec_drops_cron_mate_and_chorus(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import agent as agent_mod
    from kiro_crew.agent_materialization import swarm_agents

    monkeypatch.setattr(agent_mod, "kiro_agents_dir_path", lambda: tmp_path)
    entry = {"command": "/bin/true"}
    stock = {
        "name": "kirocrew-worker",
        "tools": [
            "fs_write",
            "@kirocrew-cron",
            "@kirocrew-core",
            "@kirocrew-mate",
            "@chorus:chorus",
            "@kirocrew-work",
            "@kirocrew-cron/cron_add",
        ],
        "allowedTools": ["@kirocrew-cron/cron_list", "@kirocrew-work/work_report"],
        "mcpServers": {
            n: entry for n in ("kirocrew-cron", "kirocrew-mate", "chorus:chorus", "kirocrew-work")
        },
    }
    (tmp_path / "kirocrew-worker.json").write_text(json.dumps(stock))
    swarm_agents.install_swarm_worker()
    spec = json.loads((tmp_path / "kirocrew-swarm-worker.json").read_text())
    for field in ("tools", "allowedTools"):
        assert not any(
            t.startswith(("@kirocrew-cron", "@kirocrew-mate", "@chorus")) for t in spec[field]
        )
    assert "@kirocrew-work" in spec["tools"] and "@kirocrew-core" not in spec["tools"]
    assert set(spec["mcpServers"]) == {"kirocrew-work"}
    assert {"kirocrew-cron", "kirocrew-mate"} <= set(spec["managedToolPolicy"]["excludeServers"])
    # Conductor mode's worker is untouched.
    assert json.loads((tmp_path / "kirocrew-worker.json").read_text()) == stock


_EXAMPLES = Path(__file__).resolve().parents[1] / "docs" / "guides" / "swarm-denies"


@pytest.mark.parametrize(
    "ref",
    [
        "@kirocrew-core/send_message",
        "@kirocrew-core/send_notification",
        "@kirocrew-core/spawn_run",
        "@kirocrew-core/task_run",
        "@kirocrew-core/workflow_run",
        "@kirocrew-cron/cron_add",
        "@kirocrew-dashboard/session_create",
        "@kirocrew-dashboard/session_send",
        "@kirocrew-mate/anything",
    ],
)
def test_the_swarm_worker_profile_denies_the_core_routes(ref: str) -> None:
    from kiro_crew.platform.governance_parts.matching import _match_mcp

    deny = json.loads((_EXAMPLES / "swarm-worker.json").read_text())["mcp"]["deny"]
    assert any(_match_mcp(ref, pattern) for pattern in deny), ref
    assert not any(_match_mcp("@kirocrew-work/work_report", p) for p in deny)


# ── ruling 5: the member cost never drops below the setting ──────────────


def test_a_low_measurement_never_lowers_the_cost_below_the_setting(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    rt = env["rt"]
    free = iter([10.0, 9.9, 9.9, 9.8])
    monkeypatch.setattr(srt.swarm_mode, "host_free_gb", lambda: next(free, 9.8))
    monkeypatch.setattr(srt.swarm_mode, "member_cost_gb", lambda cfg=None: 2.5)
    _start(env, members_at_start=2, tools="open", memory="chat")
    _run(_settle_dispatch(rt))
    assert rt.member_cost_gb == 2.5


# ── other runs, small hardening ──────────────────────────────────────────


def test_a_corrupt_board_leaves_another_runs_members_alone(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    rt = env["rt"]
    _start(env, members_at_start=2)
    _run(_settle_dispatch(rt))
    run1 = set(sb.member_sessions(_events()))
    corrupt = sb.board_key(ROOT, 2)
    for key in run1:
        env["state"].slots[key]._created_by = ROOT
    stray = _Slot("dashboard_stray", swarm_mode.SWARM_MEMBER_READ_AGENT)
    stray._created_by = ROOT
    env["state"].slots[stray.key] = stray
    monkeypatch.setattr(env["state"], "_slots", env["state"].slots, raising=False)
    monkeypatch.setattr(sb, "board_keys", lambda root, home=None: [ROOT, corrupt])
    _run(rt._orphans(corrupt, corrupt=True))
    assert "dashboard_stray" in rt.closed and not run1 & set(rt.closed)


def test_a_deleted_chats_run_name_stays_taken(home: Path) -> None:
    sb.record_brief("dashboard_old_chat", _brief(name="loss-1"))
    assert sb.delete_board("dashboard_old_chat")
    with pytest.raises(sb.SwarmError) as exc:
        sb.record_brief(ROOT, _brief(name="loss-1"))
    assert exc.value.code == "run_name_taken" and "deleted" in exc.value.message


def test_an_ended_runs_board_is_copied_into_its_folder(home: Path) -> None:
    folder = home / "ws" / "run-1"
    folder.mkdir(parents=True)
    sb.record_brief(ROOT, _brief())
    sb.start(ROOT, files=str(folder))
    sb.end_run(ROOT, sb.STATE_STOPPED, "done")
    sb.write_manifest(ROOT, sb.read_events(ROOT))
    assert (folder / "board.jsonl").read_bytes() == sb.events_path(ROOT).read_bytes()


def test_a_new_boards_directory_is_flushed(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dirs: list[Path] = []
    monkeypatch.setattr(sb, "_fsync_dir", lambda d: dirs.append(d))
    sb.record_brief(ROOT, _brief())
    assert dirs and dirs[0] == sb.events_path(ROOT).parent


def test_purge_reports_a_folder_it_could_not_remove(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = swarm_files.run_root(tmp_path, ROOT, 1)
    swarm_files.ensure_member(root, "m1")

    def refuse(path: Any, *a: Any, **k: Any) -> None:
        raise PermissionError("no")

    monkeypatch.setattr(swarm_files.shutil, "rmtree", refuse)
    assert swarm_files.delete_chat_files(ROOT, [str(root)]) == []
    assert root.exists()
