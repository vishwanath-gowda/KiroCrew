"""The fixes for the v4 build reviews.

Admission's live-session scan and worker reserve fail closed, a corrupt board's
registered name stays taken, and a checker slot not yet bound at its check limit is
closed so it is never dispatched later.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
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
from kiro_crew.dashboard.handlers import swarm as routes


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from kiro_crew import work_ledger

    monkeypatch.setattr(sb, "swarms_root", lambda home=None: tmp_path / "swarms")
    monkeypatch.setattr(routes, "daily_ceiling", lambda **k: 1000.0)
    monkeypatch.setattr(routes, "worker_reserve", lambda **k: 10.0)
    monkeypatch.setattr(work_ledger, "list_work_items", lambda root: [])
    return tmp_path


# ── GPT D1: the live-session scan and the worker reserve fail closed ─────


class _Exploding:
    def values(self) -> Any:
        raise RuntimeError("dictionary changed size during iteration")


def test_a_failed_live_session_scan_refuses_admission(home: Path) -> None:
    sb.record_brief(ROOT, sb.parse_brief({"objective": "o", "done_when": "d"}))
    state = SimpleNamespace(_slots=_Exploding())
    why = asyncio.run(
        routes.ceiling_refusal(ROOT, 0.0, what="Start", state=state, rt=SimpleNamespace(budgets={}))
    )
    assert "live sessions could not be read" in why
    with pytest.raises(routes.CeilingUnknown):
        routes.live_session_keys(state, ROOT, strict=True)
    assert routes.live_session_keys(state, ROOT) == set()  # the panel keeps going


def test_the_loop_snapshot_of_live_sessions_is_counted(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []
    monkeypatch.setattr(
        routes,
        "_usage_total",
        lambda key, *a, **k: seen.append(key) or (900.0 if key == "w" else 0.0),
    )
    sb.record_brief(ROOT, sb.parse_brief({"objective": "o", "done_when": "d"}))
    live = SimpleNamespace(key="w", _created_by=ROOT)
    state = SimpleNamespace(_slots={"w": live})
    why = asyncio.run(
        routes.ceiling_refusal(
            ROOT, 200.0, what="Start", state=state, rt=SimpleNamespace(budgets={})
        )
    )
    assert "w" in seen and "spent 900 credits" in why


def test_an_unreadable_worker_reserve_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import work_ledger
    from kiro_crew.config import loader

    monkeypatch.setattr(sb, "swarms_root", lambda home=None: tmp_path / "swarms")
    monkeypatch.setattr(routes, "daily_ceiling", lambda **k: 1000.0)
    monkeypatch.setattr(routes, "_usage_total", lambda *a, **k: 0.0)
    monkeypatch.setattr(work_ledger, "list_work_items", lambda root: [])

    def broken(*a: Any, **k: Any) -> Any:
        raise OSError("config unreadable")

    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(broken))
    why = routes.ceiling_refusal_text(ROOT, None, what="this dispatch", reserved=0.0)
    assert "worker reserve setting could not be read" in why
    assert routes.worker_reserve() == 2000.0  # the panel keeps a figure to show


# ── GPT N2: a corrupt board's registered name stays taken ─────────────────


def test_a_corrupt_boards_registered_name_stays_taken(home: Path) -> None:
    other = "dashboard_other_chat"
    sb.record_brief(other, sb.parse_brief({"objective": "o", "done_when": "d", "name": "x"}))
    sb.events_path(sb.board_key(other, 1)).write_text("{ not json\n")
    with pytest.raises(sb.SwarmError) as exc:
        sb.record_brief(ROOT, sb.parse_brief({"objective": "o", "done_when": "d", "name": "x"}))
    assert exc.value.code == "run_name_taken"
    sb.record_brief(ROOT, sb.parse_brief({"objective": "o", "done_when": "d", "name": "y"}))


# ── Opus N18: an unbound checker at its check limit is closed ────────────


def test_a_planned_checker_past_its_limit_is_closed_and_never_dispatched(
    env: dict[str, Any],  # noqa: F811
) -> None:
    _start(env, members_at_start=2, style="research", max_checks=2, check_limit_min=1)
    rt = env["rt"]
    _accepting_board(env)
    env["refuse"].update(code="rate_limited", message="slow down")
    _run(rt.tick_root(ROOT))
    _run(_settle_dispatch(rt))
    assert sb.slots_of(_events())["c1"]["state"] == sb.SLOT_PLANNED
    env["clock"][0] += 61
    _run(rt.tick_root(ROOT))
    ev = _events()
    assert sb.slots_of(ev)["c1"]["state"] == sb.SLOT_CLOSED
    settled = [e for e in ev if e.get("kind") == "check_settled"]
    assert settled and settled[-1]["reason"] == "check limit reached"
    assert "c2" in sb.slots_of(ev)
    env["refuse"].clear()
    env["clock"][0] += 20  # past the dispatch back-off, inside c2's check limit
    _run(rt.tick_root(ROOT))
    _run(_settle_dispatch(rt))
    slots = sb.slots_of(_events())
    assert slots["c1"]["state"] == sb.SLOT_CLOSED and not slots["c1"].get("session")
    assert slots["c2"]["session"]
