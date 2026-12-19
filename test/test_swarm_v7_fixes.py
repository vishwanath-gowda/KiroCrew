"""The fixes for the v7 build reviews.

The daily ceiling counts every nonterminal item of a Swarm mode chat's own ledger at
the worker reserve, so a create that survived a restart its dispatch-record append
did not is still counted. Malformed ledger or record data refuses. A created
session whose close fails stays a retried retirement, and a session the board
already names is never closed.
"""

from __future__ import annotations

import time
from typing import Any

import pytest
from test_swarm_guardrails import ROOT as RT_ROOT
from test_swarm_guardrails import _events, _run, _start
from test_swarm_guardrails import env  # noqa: F401
from test_swarm_workers import _ACCEPT, ROOT, _open_route, _record  # noqa: F401

from kiro_crew import swarm_board as sb
from kiro_crew import swarm_mode
from kiro_crew import work_ledger as wl
from kiro_crew.dashboard.handlers import swarm as swarm_routes

_CREATE = {"action": "create", "title": "w", "acceptance": _ACCEPT, "dispatch": True}


def _one_reserve_fits(mp: pytest.MonkeyPatch) -> None:
    mp.setattr(swarm_routes, "daily_ceiling", lambda **k: 1000.0)
    mp.setattr(swarm_routes, "daily_spend", lambda *a, **k: 850.0)
    mp.setattr(swarm_routes, "worker_reserve", lambda **k: 100.0)


# ── GPT N3: the restart window between the ledger create and the record ──


def test_a_create_whose_record_append_was_lost_still_counts_after_a_restart(
    _open_route: None, _floor_monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    mp = _floor_monkeypatch
    _one_reserve_fits(mp)
    assert _record({"action": "goal", "goal": "g"})[0] == 200

    def lost(*a: Any, **k: Any) -> None:
        raise OSError("the gateway stopped before the append")

    with pytest.MonkeyPatch.context() as crash:
        crash.setattr(sb, "record_dispatched_item", lost)
        status, body = _record(_CREATE)
    assert status == 200, body
    first = body["item"]["item_id"]
    assert sb.dispatched_items(ROOT) == set()  # the record never got it
    # A restart: nothing in process memory carries the admission over.
    swarm_mode.invalidate_daily(ROOT)
    status, body = _record({**_CREATE, "title": "w2"})
    assert (status, body["code"]) == (409, "daily_ceiling"), body
    assert [it.item_id for it in wl.list_work_items(ROOT)] == [first]


def test_a_plain_create_from_a_swarm_chat_is_admitted_like_a_dispatch(
    _open_route: None, _floor_monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    mp = _floor_monkeypatch
    _one_reserve_fits(mp)
    assert _record({"action": "goal", "goal": "g"})[0] == 200
    plain = {k: v for k, v in _CREATE.items() if k != "dispatch"}
    assert _record(plain)[0] == 200
    status, body = _record({**plain, "title": "w2"})
    assert (status, body["code"]) == (409, "daily_ceiling"), body


def test_malformed_ledger_or_record_data_refuses(
    _open_route: None, _floor_monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    mp = _floor_monkeypatch
    _one_reserve_fits(mp)
    mp.setattr(swarm_routes, "daily_spend", lambda *a, **k: 0.0)
    assert _record({"action": "goal", "goal": "g"})[0] == 200
    record = sb.swarm_dir(ROOT) / sb.DISPATCHED_FILE_NAME
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text('{"item_id": "it_00000001"}\n{ torn\n')
    why = swarm_routes.ceiling_refusal_text(ROOT, None, what="this dispatch", reserved=0.0)
    assert "dispatch record could not be read" in why
    record.write_bytes(b"\xff\xfe\n")
    why = swarm_routes.ceiling_refusal_text(ROOT, None, what="this dispatch", reserved=0.0)
    assert "dispatch record could not be read" in why
    record.unlink()
    wl.items_dir(ROOT).mkdir(parents=True, exist_ok=True)
    (wl.items_dir(ROOT) / "it_0badf00d.json").write_text("{ not json")
    why = swarm_routes.ceiling_refusal_text(ROOT, None, what="this dispatch", reserved=0.0)
    assert "work ledger could not be read" in why


# ── Opus N27: a timed-out check holds one thread per chat, not one per retry ──


def test_a_check_still_reading_refuses_the_chats_next_admission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(swarm_routes, "ADMISSION_CHECK_SECS", 0.05)
    monkeypatch.setattr(swarm_routes, "ceiling_refusal_text", lambda *a, **k: time.sleep(0.4))

    async def twice() -> tuple[str, str]:
        first = await swarm_routes.ceiling_refusal(ROOT, 0.0, what="Start", state=None, rt=None)
        second = await swarm_routes.ceiling_refusal(ROOT, 0.0, what="Start", state=None, rt=None)
        return first, second

    first, second = _run(twice())
    assert "took longer than" in first and "still reading" in second


# ── GPT N4 and Grok N2: the session a dispatch created ──────────────────


def test_a_failed_close_of_an_unrecorded_session_is_retried_before_a_replan(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    _start(env, members_at_start=2)
    rt = env["rt"]
    real = sb.transition

    def failing(root: str, slot: str, to: str, **kw: Any) -> Any:
        if to == sb.SLOT_DISPATCHED:
            raise OSError("board write failed")
        return real(root, slot, to, **kw)

    def m1_sessions() -> int:
        return sum(1 for c in env["created"] if " m1 attempt" in str(c.get("title", "")))

    can_close = {"ok": False}
    fake_close = rt._close_session

    async def close(root: str, key: str) -> bool:
        return await fake_close(root, key) if can_close["ok"] else False

    monkeypatch.setattr(sb, "transition", failing)
    monkeypatch.setattr(rt, "_close_session", close)
    _run(rt._dispatch_one(RT_ROOT, "m1"))
    assert m1_sessions() == 1
    assert sb.slots_of(_events())["m1"]["state"] == sb.SLOT_DISPATCHING  # not replanned
    assert rt._retiring(RT_ROOT, "m1")
    assert "m1" in sb.pending_retirements(_events())  # a restart finishes it too
    monkeypatch.setattr(sb, "transition", real)
    env["clock"][0] += 120
    _run(rt.tick_root(RT_ROOT))  # the retirement still fails: no second session
    assert m1_sessions() == 1
    can_close["ok"] = True
    env["clock"][0] += 120
    _run(rt._retry_retires())
    assert not rt._retiring(RT_ROOT, "m1")
    assert sb.slots_of(_events())["m1"]["state"] == sb.SLOT_PLANNED
    assert env["created"][0]["key"] in rt.closed


def test_a_session_the_board_names_is_not_closed_when_only_the_refresh_failed(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    _start(env, members_at_start=2)
    rt = env["rt"]
    real = sb.transition

    def landed_then_failed(root: str, slot: str, to: str, **kw: Any) -> Any:
        out = real(root, slot, to, **kw)
        if to == sb.SLOT_DISPATCHED:
            raise OSError("the events refresh failed after the write")
        return out

    monkeypatch.setattr(sb, "transition", landed_then_failed)
    _run(rt._dispatch_one(RT_ROOT, "m1"))
    key = env["created"][0]["key"]
    row = sb.slots_of(_events())["m1"]
    assert row["state"] == sb.SLOT_DISPATCHED and row["session"] == key
    assert key not in rt.closed
