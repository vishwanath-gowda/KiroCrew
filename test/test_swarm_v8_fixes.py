"""The fixes for the v8 build reviews.

A session a dispatch created is closed first when the board cannot be read or the
retirement cannot be recorded, a replan never opens a second session for the same
slot, a restart closes a member session no board names, and a plain create is
counted but not attributed to a dispatch.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_swarm_guardrails import ROOT as RT_ROOT
from test_swarm_guardrails import _events, _run, _Slot, _start
from test_swarm_guardrails import env  # noqa: F401
from test_swarm_workers import _ACCEPT, ROOT, _open_route, _record  # noqa: F401

from kiro_crew import swarm_board as sb
from kiro_crew.dashboard.handlers import swarm as swarm_routes

_REAL_TRANSITION = sb.transition


def _fail_dispatched(monkeypatch: pytest.MonkeyPatch) -> None:
    real = sb.transition

    def failing(root: str, slot: str, to: str, **kw: Any) -> Any:
        if to == sb.SLOT_DISPATCHED:
            raise OSError("board write failed")
        return real(root, slot, to, **kw)

    monkeypatch.setattr(sb, "transition", failing)


def _m1_sessions(env: dict[str, Any]) -> list[str]:  # noqa: F811
    return [c["key"] for c in env["created"] if " m1 attempt" in str(c.get("title", ""))]


# ── Opus N29 / Grok N1: the board cannot be read during cleanup ─────────


def test_an_unreadable_board_during_cleanup_closes_the_session_first(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    _start(env, members_at_start=2)
    rt = env["rt"]
    _fail_dispatched(monkeypatch)
    real_read = sb.read_events
    once = {"done": False}
    import kiro_crew.dashboard.swarm_runtime as srt_mod

    real_to_thread = srt_mod.asyncio.to_thread

    async def to_thread(fn: Any, *a: Any, **k: Any) -> Any:
        # The cleanup's own board read (``to_thread(sb.read_events, root)``) fails once.
        if fn is real_read and not once["done"]:
            once["done"] = True
            raise sb.SwarmError("board_unreadable", "EIO")
        return await real_to_thread(fn, *a, **k)

    monkeypatch.setattr(srt_mod.asyncio, "to_thread", to_thread)
    _run(rt._dispatch_one(RT_ROOT, "m1"))
    assert once["done"]
    (key,) = _m1_sessions(env)
    assert key in rt.closed  # closed although the board could not be read
    assert sb.slots_of(_events())["m1"]["state"] == sb.SLOT_PLANNED


def test_a_failed_close_and_a_failed_retire_append_open_no_second_session(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    _start(env, members_at_start=2)
    rt = env["rt"]
    _fail_dispatched(monkeypatch)
    real_system = sb.system

    def no_retire(root: str, kind: str, **kw: Any) -> Any:
        if kind == "retire":
            raise OSError("board write failed")
        return real_system(root, kind, **kw)

    monkeypatch.setattr(sb, "system", no_retire)
    can_close = {"ok": False}
    fake_close = rt._close_session

    async def close(root: str, key: str) -> bool:
        return await fake_close(root, key) if can_close["ok"] else False

    monkeypatch.setattr(rt, "_close_session", close)
    _run(rt._dispatch_one(RT_ROOT, "m1"))
    assert len(_m1_sessions(env)) == 1
    assert rt._retiring(RT_ROOT, "m1")
    assert sb.slots_of(_events())["m1"]["state"] == sb.SLOT_DISPATCHING  # not replanned
    monkeypatch.setattr(sb, "transition", _REAL_TRANSITION)
    env["clock"][0] += 120
    _run(rt.tick_root(RT_ROOT))  # the close still fails: no second session
    _run(rt._retry_unrecorded())
    assert len(_m1_sessions(env)) == 1
    can_close["ok"] = True
    env["clock"][0] += 120
    _run(rt._retry_unrecorded())
    assert not rt._retiring(RT_ROOT, "m1")
    assert _m1_sessions(env)[0] in rt.closed
    assert sb.slots_of(_events())["m1"]["state"] == sb.SLOT_PLANNED


def test_a_restart_closes_a_member_session_no_board_names(
    env: dict[str, Any],  # noqa: F811
) -> None:
    _start(env, members_at_start=2)
    rt = env["rt"]
    state = env["state"]
    stray = _Slot("dashboard_stray_member")
    stray._created_by = RT_ROOT  # type: ignore[attr-defined]
    state.slots["dashboard_stray_member"] = stray
    state._slots = state.slots  # type: ignore[attr-defined]
    _run(rt.reconcile_boot())
    assert "dashboard_stray_member" in rt.closed


# ── GPT N7: a plain create is counted, not attributed ────────────────────


def test_a_plain_create_is_counted_but_not_attributed(
    _open_route: None, _floor_monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    mp = _floor_monkeypatch
    mp.setattr(swarm_routes, "daily_ceiling", lambda **k: 1000.0)
    mp.setattr(swarm_routes, "daily_spend", lambda *a, **k: 850.0)
    mp.setattr(swarm_routes, "worker_reserve", lambda **k: 60.0)
    assert _record({"action": "goal", "goal": "g"})[0] == 200
    create = {"action": "create", "title": "w", "acceptance": _ACCEPT}
    status, body = _record(create)
    assert status == 200, body
    plain = body["item"]["item_id"]
    assert sb.dispatched_items(ROOT) == set()
    status, body = _record({**create, "title": "w2", "dispatch": True})
    assert status == 200, body  # 850 + 60 + 60 fits
    assert sb.dispatched_items(ROOT) == {
        body["item"]["item_id"]
    } and plain not in sb.dispatched_items(ROOT)
    status, body = _record({**create, "title": "w3"})
    assert (status, body["code"]) == (409, "daily_ceiling")  # both earlier items count
