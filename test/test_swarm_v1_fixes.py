"""The fixes for the v1 build reviews: board cap and read marks, the name and cap
races, delivery, close and folder failures, pacing, downtime, the daily ceiling, the
deny-profile gate, per-run servers, the swarm worker, purge, and small hardening.

The runtime cases reuse ``test_swarm_guardrails``'s fake gateway (``env``); the
board cases run on a temporary swarms root. Nothing outside ``tmp_path`` is touched.
"""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_swarm_guardrails import ROOT, _events, _run, _settle_dispatch, _Slot, _start, env  # noqa

from kiro_crew import swarm_board as sb
from kiro_crew import swarm_files, swarm_hold, swarm_mode
from kiro_crew.dashboard import swarm_runtime as srt
from kiro_crew.dashboard.handlers import swarm as routes


def _brief(**kw: Any) -> sb.Brief:
    return sb.parse_brief({"objective": "o", "done_when": "d", **kw})


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(sb, "swarms_root", lambda home=None: tmp_path / "swarms")
    return tmp_path


# ── board: the event cap and read marks ──────────────────────────────────


def test_a_full_board_refuses_member_writes_but_still_ends(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sb, "MAX_EVENTS", 6)
    monkeypatch.setattr(sb, "EVENTS_PER_MEMBER_HOUR", 0)
    sb.record_brief(ROOT, _brief(members_at_start=2))
    sb.start(ROOT)  # start + 2 planned slots: 4 events
    sb.append(ROOT, {"kind": "post", "who": "m1", "thread": "t", "text": "a"})
    sb.append(ROOT, {"kind": "post", "who": "m1", "thread": "t", "text": "b"})
    with pytest.raises(sb.SwarmError) as exc:
        sb.append(ROOT, {"kind": "post", "who": "m1", "thread": "t", "text": "c"})
    assert exc.value.code == "board_full"
    # Kiro Crew's own lifecycle events are still written: a slot moves, the run ends.
    sb.transition(ROOT, "m1", sb.SLOT_FAILED, reason="x")
    sb.end_run(ROOT, sb.STATE_STOPPED, "stopped")
    assert sb.run_state(sb.read_events(ROOT)) == sb.STATE_STOPPED


def test_the_event_cap_grows_with_members_and_time() -> None:
    small = [{"kind": "brief", "brief": {"member_cap": 2, "time_limit_min": 30}}]
    big = [{"kind": "brief", "brief": {"member_cap": 60, "time_limit_min": 600}}]
    assert sb.event_cap(small) == sb.MAX_EVENTS + sb.EVENTS_PER_MEMBER_HOUR * 2
    assert sb.event_cap(big) == sb.MAX_EVENTS + sb.EVENTS_PER_MEMBER_HOUR * 60 * 10


def test_read_marks_live_beside_the_board_not_on_it(home: Path) -> None:
    sb.record_brief(ROOT, _brief())
    sb.start(ROOT)
    before = len(sb.read_events(ROOT))
    sb.mark_read(ROOT, "m1", 3)
    sb.mark_read(ROOT, "m1", 2)  # never moves back
    assert len(sb.read_events(ROOT)) == before
    assert sb.read_mark(ROOT, "m1") == 3 and sb.read_mark(ROOT, "m2") == 0


def test_start_and_end_are_flushed_to_disk(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    synced: list[int] = []
    real = sb.os.fsync
    monkeypatch.setattr(sb.os, "fsync", lambda fd: (synced.append(fd), real(fd)))
    sb.record_brief(ROOT, _brief())
    sb.start(ROOT)
    n = len(synced)
    assert n >= 2  # the brief and the start
    sb.append(ROOT, {"kind": "post", "who": "m1", "thread": "t", "text": "a"})
    assert len(synced) == n  # an ordinary post is not


# ── board: the name and cap races ─────────────────────────────────────────


def _together(n: int, fn: Any) -> list[Any]:
    barrier = threading.Barrier(n)
    out: list[Any] = [None] * n

    def go(i: int) -> None:
        barrier.wait()
        try:
            out[i] = fn(i)
        except sb.SwarmError as exc:
            out[i] = exc.code

    threads = [threading.Thread(target=go, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    return out


def test_two_briefs_with_one_name_at_once_open_one_run(home: Path) -> None:
    got = _together(4, lambda i: sb.record_brief(ROOT, _brief(name="same"), run="new")["run"])
    assert sorted(x for x in got if isinstance(x, int)) == [1]
    assert got.count("run_name_taken") == 3
    assert sb.run_numbers(ROOT) == [1]


def test_new_runs_at_once_never_pass_the_cap(home: Path) -> None:
    got = _together(4, lambda i: sb.record_brief(ROOT, _brief(), run="new", cap=2)["run"])
    assert sorted(x for x in got if isinstance(x, int)) == [1, 2]
    assert got.count("swarm_cap") == 2


def test_starts_at_once_never_pass_the_live_cap(home: Path) -> None:
    keys = [str(sb.record_brief(ROOT, _brief(), run="new")["board"]) for _ in range(3)]
    got = _together(3, lambda i: len(sb.start(keys[i], cap=1)))
    assert got.count("swarm_cap") == 2
    assert sum(1 for st in sb.run_states(ROOT).values() if st == sb.STATE_RUNNING) == 1


def test_a_name_another_chat_has_is_refused(home: Path) -> None:
    sb.record_brief("dashboard_other_chat", _brief(name="loss"))
    with pytest.raises(sb.SwarmError) as exc:
        sb.record_brief(ROOT, _brief(name="loss"))
    assert exc.value.code == "run_name_taken" and "another Swarm mode chat" in exc.value.message


# ── board: active time, downtime and the manifest ─────────────────────────


def test_downtime_moves_the_deadline(home: Path) -> None:
    sb.record_brief(ROOT, _brief(time_limit_min=10))
    sb.start(ROOT, now=1000.0)
    sb.system(ROOT, "downtime", secs=300.0, down_from=1100.0, down_to=1400.0)
    events = sb.read_events(ROOT)
    assert sb.deadline_of(events) == 1000.0 + 600 + 300
    assert sb.run_state(events, 1000.0 + 700) == sb.STATE_RUNNING
    assert sb.run_state(events, 1000.0 + 901) == sb.STATE_EXPIRED
    assert sb.board_view(events, 1200.0)["downtime_secs"] == 300.0


def test_the_manifest_lands_in_the_run_folder(home: Path) -> None:
    folder = home / "ws" / "swarm-runs" / "c" / "run-1"
    folder.mkdir(parents=True)
    sb.record_brief(ROOT, _brief(name="m-1", model="model-a"))
    sb.start(ROOT, files=str(folder), extra={"servers": ["a"]})
    path = sb.write_manifest(ROOT, sb.read_events(ROOT))
    data = json.loads(Path(str(path)).read_text())
    assert data["name"] == "m-1" and data["state"] == sb.STATE_RUNNING
    assert data["servers"] == ["a"] and data["downtime_secs"] == 0.0


# ── runtime: delivery, close and folder failures ──────────────────────────


def test_a_seed_not_delivered_is_retried_then_replaced(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    rt = env["rt"]

    async def undelivered(root: str, key: str, text: str, *, seed: bool = False) -> bool:
        return False

    monkeypatch.setattr(rt, "_deliver", undelivered)
    _start(env, members_at_start=2)
    for _ in range(srt.SEED_ATTEMPTS + 2):
        env["clock"][0] += srt.DISPATCH_RETRY_SECS + 1
        _run(_settle_dispatch(rt))
    events = _events()
    slots = sb.slots_of(events)
    assert slots["m1"]["state"] != sb.SLOT_SEEDED
    reasons = [e.get("reason", "") for e in events if e.get("kind") == "slot"]
    assert any("not delivered after" in r for r in reasons), reasons
    assert rt.closed  # the undelivered session was closed


def test_a_close_that_fails_keeps_the_member_bound_and_retries(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    rt = env["rt"]
    _start(env, members_at_start=2)
    _run(_settle_dispatch(rt))
    fails = {"on": True}

    async def close(root: str, key: str) -> bool:
        if fails["on"]:
            return False
        rt.closed.append(key)
        return True

    monkeypatch.setattr(rt, "_close_session", close)
    _run(rt.finish(ROOT, sb.STATE_STOPPED, "stop"))
    slots = sb.slots_of(_events())
    assert all(s["state"] != sb.SLOT_CLOSED for s in slots.values())
    fails["on"] = False
    _run(rt.tick_root(ROOT))
    assert {s["state"] for s in sb.slots_of(_events()).values()} == {sb.SLOT_CLOSED}


def test_a_member_whose_folder_cannot_be_set_is_closed_and_replanned(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path  # noqa: F811
) -> None:
    rt = env["rt"]

    async def no_cwd(key: str, path: str) -> bool:
        return False

    monkeypatch.setattr(rt, "_set_member_cwd", no_cwd)
    b = sb.parse_brief({"objective": "o", "done_when": "d", "members_at_start": 2})
    sb.record_brief(ROOT, b)
    sb.start(ROOT, allowance=1.0, now=env["clock"][0], files=str(tmp_path / "run-1"))
    rt.track(ROOT)
    _run(_settle_dispatch(rt))
    slots = sb.slots_of(_events())
    assert {s["state"] for s in slots.values()} == {sb.SLOT_PLANNED}
    assert rt.closed and not rt.delivered


def test_an_unreadable_config_changes_nothing(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    rt = env["rt"]
    _start(env, members_at_start=2)
    rt.track(ROOT)
    monkeypatch.setattr(srt.swarm_mode, "preview_state", lambda cfg=None: None)
    _run(rt.tick())
    assert sb.run_state(_events()) == sb.STATE_RUNNING
    monkeypatch.setattr(srt.swarm_mode, "preview_state", lambda cfg=None: False)
    _run(rt.tick())
    assert sb.run_state(_events()) == sb.STATE_STOPPED


def test_member_starts_are_paced_by_one_members_cost(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    rt = env["rt"]
    asked: list[float] = []
    free = iter([10.0, 7.0, 7.0, 4.5, 4.5, 2.0])

    def hold(cfg: Any = None, extra_gb: float = 0.0) -> Any:
        asked.append(extra_gb)
        return None

    monkeypatch.setattr(srt.swarm_mode, "member_memory_hold", hold)
    monkeypatch.setattr(srt.swarm_mode, "host_free_gb", lambda: next(free, 2.0))
    monkeypatch.setattr(srt.swarm_mode, "member_cost_gb", lambda cfg=None: 1.0)
    _start(env, members_at_start=2, tools="open", memory="chat")
    _run(_settle_dispatch(rt))
    assert asked[0] == 1.0  # the first start is judged with one member's cost added
    # The measured drop (3 GB) raised the estimate for the next start.
    assert asked[1] > 1.0 and rt.member_cost_gb is not None and rt.member_cost_gb > 1.0


# ── runtime: restart ──────────────────────────────────────────────────────


def test_a_restart_records_downtime_and_wakes_joined_members(
    env: dict[str, Any],  # noqa: F811
) -> None:
    rt = env["rt"]
    _start(env, members_at_start=2)
    _run(_settle_dispatch(rt))
    for row in sb.slots_of(_events()).values():
        sb.join(ROOT, row["session"])
    sb.touch_heartbeat(env["clock"][0])
    env["clock"][0] += 600
    rt._roots = {ROOT}
    _run(rt.reconcile_boot())
    events = _events()
    down = [e for e in events if e.get("kind") == "downtime"]
    assert down and down[0]["secs"] == pytest.approx(600, abs=1)
    joined = {r["session"] for r in sb.slots_of(events).values()}
    woken = {k for k, v in rt._wake_pending.items() if v}
    assert joined and joined <= woken  # every joined member gets one exempt wake


def test_a_corrupt_board_after_restart_closes_stamped_members(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    rt = env["rt"]
    member = _Slot("dashboard_member_9", swarm_mode.SWARM_MEMBER_READ_AGENT)
    member._created_by = ROOT
    env["state"].slots[member.key] = member
    monkeypatch.setattr(env["state"], "_slots", env["state"].slots, raising=False)
    _run(rt._orphans(ROOT, corrupt=True))
    assert "dashboard_member_9" in rt.closed


# ── runtime: the orchestrator's wakes are coalesced ──────────────────────


def test_orchestrator_wakes_inside_the_gap_are_coalesced(env: dict[str, Any]) -> None:  # noqa: F811
    rt = env["rt"]
    _run(rt.wake_facilitator(ROOT, "member m1 asks"))
    _run(rt.wake_facilitator(ROOT, "member m2 asks"))
    to_root = [t for k, t in rt.delivered if k == ROOT]
    assert len(to_root) == 1
    env["clock"][0] += srt.WAKE_MIN_GAP_SECS + 1
    _run(rt.tick())
    to_root = [t for k, t in rt.delivered if k == ROOT]
    assert len(to_root) == 2 and "m2" in to_root[-1]
    _run(rt.wake_facilitator(ROOT, "the swarm run ended: stopped", urgent=True))
    assert len([t for k, t in rt.delivered if k == ROOT]) == 3


# ── handlers: deny profiles, daily ceiling, servers, purge ───────────────


@pytest.fixture
def profiles_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from kiro_crew.platform import governance_profiles as gp

    d = tmp_path / "profiles"
    d.mkdir()
    monkeypatch.setattr(gp, "_PROFILES_DIR", d)
    gp.reset_store()
    yield d
    gp.reset_store()


_EXAMPLES = Path(__file__).resolve().parents[1] / "docs" / "guides" / "swarm-denies"


def _install_examples(d: Path, real: bool) -> None:
    from kiro_crew.platform import governance_profiles as gp

    for src in _EXAMPLES.glob("*.json"):
        text = src.read_text()
        if real:
            for marker in swarm_mode.DENY_PLACEHOLDERS:
                text = text.replace(marker, "Own" + str(abs(hash(marker)) % 1000))
        (d / src.name).write_text(text)
    gp.reset_store()


def test_start_needs_the_deny_profiles_and_not_the_examples(profiles_dir: Path) -> None:
    brief = _brief(tools="open")
    assert "no deny profile is bound" in routes.deny_profile_refusal(brief)
    _install_examples(profiles_dir, real=False)
    assert "still holds the example values" in routes.deny_profile_refusal(brief)
    _install_examples(profiles_dir, real=True)
    assert routes.deny_profile_refusal(brief) == ""
    assert routes.deny_profile_refusal(_brief()) == ""


def test_the_daily_ceiling_refuses_past_its_figure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(routes, "daily_ceiling", lambda **k: 1000.0)
    monkeypatch.setattr(routes, "daily_spend", lambda *a, **k: 900.0)
    assert routes.ceiling_refusal_text(ROOT, 50.0, what="Start") == ""
    why = routes.ceiling_refusal_text(ROOT, 200.0, what="Start")
    assert "daily ceiling of 1000" in why and "would pass it" in why
    monkeypatch.setattr(routes, "daily_spend", lambda *a, **k: 1000.0)
    assert routes.ceiling_refusal_text(ROOT, 0.0, what="this dispatch")
    monkeypatch.setattr(routes, "daily_ceiling", lambda **k: 0.0)
    assert routes.ceiling_refusal_text(ROOT, 1e9, what="Start") == ""


def test_a_dispatch_is_checked_only_from_a_swarm_root(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(routes, "daily_ceiling", lambda **k: 10.0)
    monkeypatch.setattr(routes, "daily_spend", lambda *a, **k: 10.0)
    root = _Slot(ROOT, swarm_mode.SWARM_AGENT)
    root.agent_kind = "template"
    plain = _Slot("dashboard_plain", "kirocrew")
    state = SimpleNamespace(get_slot={ROOT: root, "dashboard_plain": plain}.get, _slots={})
    refused = asyncio.run(routes.dispatch_ceiling_refusal(state, ROOT))
    assert refused is not None and refused.status == 409
    assert asyncio.run(routes.dispatch_ceiling_refusal(state, "dashboard_plain")) is None


def test_a_swarm_roots_worker_opens_on_the_swarm_worker_spec() -> None:
    root = _Slot(ROOT, swarm_mode.SWARM_AGENT)
    root.agent_kind = "template"
    plain = _Slot("dashboard_plain", "kirocrew-conductor")
    state = SimpleNamespace(get_slot={ROOT: root, "dashboard_plain": plain}.get, _slots={})
    assert swarm_mode.worker_agent_for(state, ROOT, "kirocrew-worker", "") == (
        swarm_mode.SWARM_WORKER_AGENT,
        "template",
    )
    assert swarm_mode.worker_agent_for(state, "dashboard_plain", "kirocrew-worker", "") == (
        "kirocrew-worker",
        "",
    )
    # e2e v6 (Grok N10): any other agent from a swarm chat opens as the swarm worker.
    assert swarm_mode.worker_agent_for(state, ROOT, "other", "") == (
        swarm_mode.SWARM_WORKER_AGENT,
        "template",
    )


def test_a_server_allowlist_gets_its_own_spec_and_deny_profile(
    profiles_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import agent as agent_mod
    from kiro_crew.agent_materialization import swarm_agents
    from kiro_crew.platform import governance_profiles as gp

    _install_examples(profiles_dir, real=True)
    agents = tmp_path / "agents"
    monkeypatch.setattr(agent_mod, "kiro_agents_dir_path", lambda: agents)
    entry = {"command": "/bin/true", "args": []}
    monkeypatch.setattr(
        swarm_agents, "_person_servers", lambda: {"cc_a": entry, "cc_b": entry, "slack": entry}
    )
    extra, bad = routes._member_spec_for(_brief(tools="open", servers=["nope"]))
    assert "nope" in bad
    extra, bad = routes._member_spec_for(_brief(tools="open", servers=["cc_a"]))
    assert bad == "" and extra["servers"] == ["cc_a"]
    name = extra["member_agent"]
    assert swarm_mode.is_member_agent(name)
    spec = json.loads((agents / f"{name}.json").read_text())
    assert set(spec["mcpServers"]) == {"kirocrew-swarm-board", "cc_a"}
    gp.poll_profiles_fresh()
    assert gp.resolve_task_bound_profile(name) is not None
    whole, bad = routes._member_spec_for(_brief(tools="open"))
    assert bad == "" and whole == {
        "servers": ["cc_a", "cc_b", "slack"],
        "servers_scope": "all configured servers (3)",
    }


def test_purge_needs_confirm_and_removes_only_ended_runs(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ended = swarm_files.run_root(home / "ws", ROOT, 1)
    live = swarm_files.run_root(home / "ws", ROOT, 2)
    for p in (ended, live):
        swarm_files.ensure_member(p, "m1")
    sb.record_brief(ROOT, _brief())
    sb.start(ROOT, files=str(ended))
    sb.end_run(ROOT, sb.STATE_STOPPED, "done")
    k2 = str(sb.record_brief(ROOT, _brief(), run="new")["board"])
    sb.start(k2, files=str(live))

    async def no_gate(request: Any, operation: str) -> tuple[str, None]:
        return ROOT, None

    monkeypatch.setattr(routes, "_panel_gate", no_gate)
    monkeypatch.setattr(routes, "audit", lambda *a, **k: None)

    class _Req:
        def __init__(self, body: dict[str, Any]) -> None:
            self._b = body
            self.can_read_body = True

        async def json(self) -> dict[str, Any]:
            return self._b

    resp = asyncio.run(routes.api_chat_swarm_purge(_Req({})))
    assert resp.status == 400 and ended.exists()
    resp = asyncio.run(routes.api_chat_swarm_purge(_Req({"confirm": "purge"})))
    assert json.loads(resp.body)["removed"] == [str(ended)]
    assert not ended.exists() and live.exists()


# ── small hardening ──────────────────────────────────────────────────────


def test_a_corrupt_hold_file_keeps_the_last_holds(tmp_path: Path) -> None:
    swarm_hold.set_home(tmp_path)
    try:
        swarm_hold.add_reason(ROOT, swarm_hold.REASON_PERSON, ["k1"])
        assert swarm_hold._read().get(ROOT)
        swarm_hold._path().write_text("{ not json")
        assert swarm_hold._read().get(ROOT)  # still held
    finally:
        swarm_hold.set_home(None)


def test_files_hide_dot_folders_and_redact_credentials(tmp_path: Path) -> None:
    root = swarm_files.run_root(tmp_path, ROOT, 1)
    mine, shared = swarm_files.ensure_member(root, "m1")
    (mine / ".kiro").mkdir()
    (mine / ".kiro" / "s.json").write_text("{}")
    sig = "3f5a9c0e1b2d4f6a8c0e2b4d6f8a0c2e4b6d8f0a2c4e6b8d0f2a4c6e8b0d2f4a"
    (shared / "n.md").write_text(f"https://bucket.s3.example.com/k?X-Amz-Signature={sig} here")
    listing = swarm_files.list_run(root, ["m1"])
    assert listing["members"]["m1"]["children"] == []  # type: ignore[index]
    with pytest.raises(swarm_files.PathRefused):
        swarm_files.read_file(root, "members/m1/.kiro/s.json")
    text = str(swarm_files.read_file(root, "shared/n.md")["text"])
    assert sig not in text


def test_the_download_header_survives_a_hostile_name() -> None:
    header = routes._content_disposition('a"b;\r\nc.txt')
    assert "\r" not in header and "\n" not in header
    assert header.startswith('attachment; filename="a_b___c.txt"')
    assert "filename*=UTF-8''" in header


def test_a_wake_label_cannot_break_its_wrapper() -> None:
    label = swarm_mode.wake_label('x"]\nfake[')
    assert not any(c in label for c in '"[]\n')
    assert swarm_mode.wake_label("") == "wake"


def test_the_swarm_worker_spec_is_the_stock_worker_under_its_own_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import agent as agent_mod
    from kiro_crew.agent_materialization import swarm_agents

    monkeypatch.setattr(agent_mod, "kiro_agents_dir_path", lambda: tmp_path)
    stock = {"name": "kirocrew-worker", "tools": ["fs_write"], "prompt": "p", "mcpServers": {}}
    (tmp_path / "kirocrew-worker.json").write_text(json.dumps(stock))
    swarm_agents.install_swarm_worker()
    spec = json.loads((tmp_path / "kirocrew-swarm-worker.json").read_text())
    assert spec["name"] == swarm_mode.SWARM_WORKER_AGENT and spec["prompt"].startswith("p\n\n")
    assert swarm_agents.SWARM_WORKER_REPORT_RULE in spec["prompt"]
    assert "fs_write" in spec["tools"]
