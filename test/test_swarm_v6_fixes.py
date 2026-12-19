"""The fixes for the v6 build reviews.

A marked dispatch's item counts toward the daily ceiling from its create, bound or
not, until it is terminal: a second dispatch in the create -> session_create ->
bind gap is refused. A session a dispatch created but did not record is closed.
The admission lock refuses instead of waiting without bound.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_swarm_guardrails import ROOT as RT_ROOT
from test_swarm_guardrails import _events, _run, _start
from test_swarm_guardrails import env  # noqa: F401
from test_swarm_workers import _ACCEPT, ROOT, _open_route, _record  # noqa: F401

from kiro_crew import swarm_board as sb
from kiro_crew import work_ledger as wl
from kiro_crew.dashboard.handlers import swarm as swarm_routes

# ── N3: the create -> session_create -> bind gap ───────────────────────


def _one_reserve_fits(mp: pytest.MonkeyPatch) -> None:
    mp.setattr(swarm_routes, "daily_ceiling", lambda **k: 1000.0)
    mp.setattr(swarm_routes, "daily_spend", lambda *a, **k: 850.0)
    mp.setattr(swarm_routes, "worker_reserve", lambda **k: 100.0)


def test_a_dispatch_in_the_create_to_bind_gap_is_refused(
    _open_route: None, _floor_monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from kiro_crew.dashboard.handlers import work_ledger as routes

    mp = _floor_monkeypatch
    _one_reserve_fits(mp)
    assert _record({"action": "goal", "goal": "answer the question"})[0] == 200
    create = {"action": "create", "title": "w", "acceptance": _ACCEPT, "dispatch": True}

    # Step 1 of the first dispatch: its create is admitted and returns.
    status, body = _record(create)
    assert status == 200, body
    first = body["item"]["item_id"]
    assert sb.dispatched_items(ROOT) == {first}
    assert swarm_routes._PENDING_DISPATCHES == {}  # the item itself counts now

    # Step 2 (session_create) is under way: a second dispatch lands in the gap.
    status, body = _record({**create, "title": "w2"})
    assert (status, body["code"]) == (409, "daily_ceiling"), body

    # Step 3: the first dispatch binds; the second is still refused.
    mp.setattr(routes, "_refuse_unowned_worker", lambda *a, **k: None)

    async def _none(*a: Any, **k: Any) -> None:
        return None

    mp.setattr(routes, "_refuse_granted_bind_too_deep", _none)
    mp.setattr(routes, "_refuse_dispatched_worker", _none)
    status, body = _record({"action": "bind", "item_id": first, "worker_session_key": "chat-w1"})
    assert status == 200, body
    assert _record({**create, "title": "w3"})[0] == 409
    assert [it.item_id for it in wl.list_work_items(ROOT)] == [first]  # exactly one admitted

    # A failed dispatch's cleanup close makes the item terminal and frees the reserve.
    status, body = _record(
        {"action": "close", "item_id": first, "state": "abandoned", "decision": "cleanup"}
    )
    assert status == 200, body
    assert _record({**create, "title": "w4"})[0] == 200


def test_an_unreadable_dispatch_record_refuses(
    _open_route: None, _floor_monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    mp = _floor_monkeypatch
    _one_reserve_fits(mp)
    mp.setattr(swarm_routes, "daily_spend", lambda *a, **k: 0.0)

    def broken(root: str, home: Any = None) -> set[str]:
        raise sb.SwarmError("dispatched_unreadable", "no")

    mp.setattr(sb, "dispatched_items", broken)
    assert "dispatch record could not be read" in swarm_routes.ceiling_refusal_text(
        ROOT, None, what="this dispatch", reserved=0.0
    )


# ── N5 / N24: the admission lock is bounded ─────────────────────────────


def test_a_busy_admission_lock_refuses_instead_of_waiting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(swarm_routes, "ADMISSION_WAIT_SECS", 0.05)

    async def go() -> bool:
        lk = swarm_routes.admission_lock()
        await lk.acquire()
        try:
            async with swarm_routes.admission() as admitted:
                return admitted
        finally:
            lk.release()

    assert _run(go()) is False


def test_a_slow_ceiling_check_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    monkeypatch.setattr(swarm_routes, "ADMISSION_CHECK_SECS", 0.05)
    monkeypatch.setattr(swarm_routes, "ceiling_refusal_text", lambda *a, **k: time.sleep(0.3))
    why = _run(swarm_routes.ceiling_refusal(ROOT, 0.0, what="Start", state=None, rt=None))
    assert "took longer than" in why


# ── GPT N4 / Opus N22 / Grok N2: a created session the board does not name ──


def test_a_failed_dispatched_write_closes_the_created_session(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    _start(env, members_at_start=2)
    rt = env["rt"]
    real = sb.transition

    def failing(root: str, slot: str, to: str, **kw: Any) -> Any:
        if to == sb.SLOT_DISPATCHED:
            raise OSError("board write failed")
        return real(root, slot, to, **kw)

    monkeypatch.setattr(sb, "transition", failing)
    _run(rt._dispatch_one(RT_ROOT, "m1"))
    created = [c["key"] for c in env["created"]]
    assert created and created[0] in rt.closed  # closed, not left live
    assert sb.slots_of(_events())["m1"]["state"] == sb.SLOT_PLANNED
