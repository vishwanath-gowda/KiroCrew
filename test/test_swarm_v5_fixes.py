"""The fixes for the v5 build reviews.

One gateway-wide admission lock: two admissions that each fit the daily ceiling
alone but not together admit exactly one. A checker's close waits on the runtime's
own in-flight dispatch, a failed dispatch no longer leaves its slot in
``dispatching``, and a claim that wins the close race leaves the check open.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from test_swarm_guardrails import (  # noqa: F401
    ROOT,
    _accepting_board,
    _events,
    _run,
    _settle_dispatch,
    _start,
    env,
)

from kiro_crew import swarm_board as sb
from kiro_crew import swarm_mode
from kiro_crew.dashboard import swarm_runtime as srt
from kiro_crew.dashboard.handlers import swarm as routes

# ── GPT N3: one admission at a time, with its reservation ───────────────


class _Root:
    def __init__(self, key: str) -> None:
        self.key = key
        self.agent = swarm_mode.SWARM_AGENT
        self.agent_kind = "template"


def _ceiling(monkeypatch: pytest.MonkeyPatch, spent: float, reserve: float) -> None:
    monkeypatch.setattr(routes, "daily_ceiling", lambda **k: 1000.0)
    monkeypatch.setattr(routes, "daily_spend", lambda *a, **k: spent)
    monkeypatch.setattr(routes, "worker_reserve", lambda **k: reserve)
    _WRITTEN.clear()
    monkeypatch.setattr(routes, "_open_workers", lambda root: len(_WRITTEN))


#: The work items the fake ledger write below made (the ceiling counts each).
_WRITTEN: list[str] = []


async def _dispatch_request(state: Any) -> web.Response:
    """One ``work_ledger_record`` dispatch: the check, then a slow ledger write."""

    async def write() -> web.Response:
        refused = await routes.dispatch_ceiling_refusal(state, ROOT)
        if refused is not None:
            return refused
        await asyncio.sleep(0.05)  # the other admission arrives while this one writes
        _WRITTEN.append("it")
        return web.json_response({"ok": True})

    return await routes.holding_dispatch_reservations(write())


def test_two_concurrent_dispatches_that_fit_alone_admit_exactly_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sb, "swarms_root", lambda home=None: tmp_path / "swarms")
    _ceiling(monkeypatch, spent=850.0, reserve=100.0)  # one reserve fits, two do not
    state = type("S", (), {"get_slot": {ROOT: _Root(ROOT)}.get, "_slots": {}})()

    async def both() -> list[int]:
        out = await asyncio.gather(_dispatch_request(state), _dispatch_request(state))
        return sorted(r.status for r in out)

    assert _run(both()) == [200, 409]
    assert len(_WRITTEN) == 1
    _WRITTEN.clear()  # that worker's item is closed
    assert _run(_dispatch_request(state)).status == 200  # alone, it fits


def test_a_start_and_a_dispatch_that_fit_alone_admit_exactly_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import swarm_hold
    from kiro_crew.dashboard import session_control as sc

    monkeypatch.setattr(sb, "swarms_root", lambda home=None: tmp_path / "swarms")
    swarm_hold.set_home(tmp_path)
    monkeypatch.setattr(routes.swarm_mode, "preview_on", lambda cfg=None: True)
    monkeypatch.setattr(routes.swarm_mode, "preview_state", lambda cfg=None: True)
    monkeypatch.setattr(srt, "audit", lambda *a, **k: None)
    monkeypatch.setattr(routes, "audit", lambda *a, **k: None)
    monkeypatch.setattr(routes, "deny_profile_refusal", lambda brief: "")
    monkeypatch.setattr(routes, "_allowance", lambda root: 1.0)
    monkeypatch.setattr(srt, "START_ENABLED", True)
    monkeypatch.setattr(sc, "session_control_enabled", lambda: True)
    _ceiling(monkeypatch, spent=0.0, reserve=200.0)  # the budget 900 plus 200 > 1000
    srt.reset_for_tests()
    state = type("S", (), {"get_slot": {ROOT: _Root(ROOT)}.get, "_slots": {}})()
    rt = srt.get(state)
    assert rt is not None

    async def _tick(root: str) -> None:
        return None

    monkeypatch.setattr(rt, "tick_root", _tick)
    sb.record_brief(
        ROOT, sb.parse_brief({"objective": "o", "done_when": "d", "budget_credits": 900})
    )

    async def both() -> tuple[Any, int]:
        started, dispatched = await asyncio.gather(
            routes._start_run(state, rt, ROOT), _dispatch_request(state)
        )
        return started, dispatched.status

    try:
        started, dispatched = _run(both())
    finally:
        srt.reset_for_tests()
        swarm_hold.set_home(None)
    admitted = [started is None, dispatched == 200]
    assert admitted.count(True) == 1, (started, dispatched)


# ── Opus N20/N21, Grok minor: the checker close and an in-flight dispatch ──


def _checker_planned(env: dict[str, Any]) -> Any:  # noqa: F811
    _start(env, members_at_start=2, style="research", max_checks=2, check_limit_min=1)
    rt = env["rt"]
    _accepting_board(env)
    env["refuse"].update(code="rate_limited", message="slow down")
    _run(rt.tick_root(ROOT))
    _run(_settle_dispatch(rt))
    assert sb.slots_of(_events())["c1"]["state"] == sb.SLOT_PLANNED
    return rt


def _settled() -> list[dict[str, Any]]:
    return [e for e in _events() if e.get("kind") == "check_settled"]


def test_a_failed_dispatch_goes_back_to_planned_and_the_check_settles(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from kiro_crew.dashboard import session_control as sc

    rt = _checker_planned(env)

    async def broken(*a: Any, **k: Any) -> Any:
        raise RuntimeError("backend went away")

    env["refuse"].clear()
    fake = sc.create_session
    monkeypatch.setattr(sc, "create_session", broken)
    env["clock"][0] += 20
    _run(rt._dispatch_one(ROOT, "c1"))  # the gateway's task wrapper, which the fake skips
    row = sb.slots_of(_events())["c1"]
    assert row["state"] == sb.SLOT_PLANNED  # not stuck dispatching
    assert (ROOT, "c1") not in rt._dispatching
    monkeypatch.setattr(sc, "create_session", fake)
    env["clock"][0] += 61
    rt._retry_at[(ROOT, "c1")] = env["clock"][0] + 1000  # its retry is not due yet
    _run(rt.tick_root(ROOT))
    assert sb.slots_of(_events())["c1"]["state"] == sb.SLOT_CLOSED
    assert _settled() and _settled()[-1]["reason"] == "check limit reached"


def test_a_board_dispatching_slot_with_no_task_is_closed_and_settles(
    env: dict[str, Any],  # noqa: F811
) -> None:
    rt = _checker_planned(env)
    sb.transition(ROOT, "c1", sb.SLOT_DISPATCHING, attempt="a", title="t")
    rt._events.pop(ROOT, None)
    env["clock"][0] += 61
    _run(rt.tick_root(ROOT))
    assert sb.slots_of(_events())["c1"]["state"] == sb.SLOT_CLOSED
    assert _settled()


def test_an_in_flight_dispatch_holds_the_close_until_it_lands(
    env: dict[str, Any],  # noqa: F811
) -> None:
    rt = _checker_planned(env)
    env["clock"][0] += 61
    rt._dispatching.add((ROOT, "c1"))  # a dispatch task that has not claimed yet
    _run(rt.tick_root(ROOT))
    assert sb.slots_of(_events())["c1"]["state"] == sb.SLOT_PLANNED and not _settled()
    rt._dispatching.discard((ROOT, "c1"))
    _run(rt.tick_root(ROOT))
    assert sb.slots_of(_events())["c1"]["state"] == sb.SLOT_CLOSED and _settled()


def test_a_claim_that_wins_the_close_race_leaves_the_check_open(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    rt = _checker_planned(env)
    real = sb.transition
    raced = {"done": False}

    def claim_first(root: str, slot: str, to: str, **kw: Any) -> Any:
        if slot == "c1" and to == sb.SLOT_CLOSED and not raced["done"]:
            raced["done"] = True
            real(root, "c1", sb.SLOT_DISPATCHING, expect=[sb.SLOT_PLANNED], attempt="a", title="t")
        return real(root, slot, to, **kw)

    monkeypatch.setattr(sb, "transition", claim_first)
    env["clock"][0] += 61
    rt._retry_at[(ROOT, "c1")] = env["clock"][0] + 1000  # no real dispatch this tick
    _run(rt.tick_root(ROOT))
    assert raced["done"]
    assert sb.slots_of(_events())["c1"]["state"] == sb.SLOT_DISPATCHING and not _settled()
