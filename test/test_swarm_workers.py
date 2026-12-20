"""Swarm mode's workers: the orchestrator uses Conductor mode's work ledger as it is.

The facilitator (a Swarm mode root) opens its ledger and creates a dispatch item
through the real ``POST /api/work-ledger/record`` handler, the same way a
Conductor mode chat does; the Swarm panel's view lists that item as a worker.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew import swarm_board as sb
from kiro_crew import work_ledger as wl
from kiro_crew.dashboard.handlers import swarm as swarm_routes
from kiro_crew.dashboard.handlers import work_ledger as routes

ROOT = "chat-9-swarmroot"
#: A machine-checkable bar: a Swarm mode chat refuses an unplanned human_approval
#: one (e2e v9, GPT M5).
_ACCEPT = {"kind": "file", "path": "/tmp/swarm-worker-report.md"}


class _Slot:
    key = ROOT
    agent = "kirocrew-swarm"
    agent_kind = "template"
    mode = ""
    memory_mode = "persistent"


@pytest.fixture(autouse=True)
def _open_route(tmp_path, _floor_monkeypatch: pytest.MonkeyPatch) -> None:
    mp = _floor_monkeypatch
    mp.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    mp.setattr(sb, "swarms_root", lambda home=None: tmp_path / "swarms")

    async def _recognized(*a: Any, **k: Any) -> None:
        return None

    mp.setattr(routes, "_recognize_session", _recognized)
    mp.setattr(routes, "_is_restricted_session", lambda *a: False)
    mp.setattr(routes, "reaches_a_channel", lambda state, sk: False)
    mp.setattr(routes.crew_log_emit, "enabled", lambda: True)
    mp.setattr(routes, "unit_for_session_key", lambda sessions, key: f"unit:{key}")
    mp.setattr(routes.crew_log_emit, "on_work_recorded", lambda unit, data: True)


def _req(body: dict[str, Any]) -> web.Request:
    app = web.Application()
    state = MagicMock()
    state.get_slot = MagicMock(return_value=_Slot())
    app["state"] = state
    req = make_mocked_request(
        "POST", "/api/work-ledger/record", app=app, headers={"X-Session-Key": ROOT}
    )
    req["internal_auth"] = True
    req.json = AsyncMock(return_value=body)  # type: ignore[method-assign]
    return req


def _record(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    resp = asyncio.run(routes.api_work_ledger_record(_req(body)))
    return resp.status, json.loads(resp.text)


def test_a_swarm_root_dispatches_through_the_unchanged_ledger(
    _floor_monkeypatch: pytest.MonkeyPatch,
) -> None:
    create = {"action": "create", "title": "write the report", "acceptance": _ACCEPT}
    status, body = _record({**create, "dispatch": True})
    assert (status, body["code"]) == (404, wl.CODE_NO_LEDGER)  # the same rule as a conductor
    status, _ = _record({"action": "goal", "goal": "answer the question"})
    assert status == 200
    status, body = _record({**create, "dispatch": True})
    assert status == 200, body
    (item,) = wl.list_work_items(ROOT)
    assert item.title == "write the report"
    _floor_monkeypatch.setattr(swarm_routes, "_usage_total", lambda key, since=None: 0.0)
    workers = swarm_routes._workers(ROOT)
    assert [(w["item_id"], w["title"]) for w in workers] == [(item.item_id, "write the report")]


def test_the_panel_view_lists_workers_beside_runs_and_a_chat_total(
    _floor_monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.dashboard import swarm_runtime

    _record({"action": "goal", "goal": "g"})
    _record({"action": "create", "title": "w1", "acceptance": _ACCEPT})
    sb.record_brief(ROOT, sb.parse_brief({"objective": "o", "done_when": "d"}))
    spend = {ROOT: 1.5}
    _floor_monkeypatch.setattr(
        swarm_routes, "_usage_total", lambda key, since=None: spend.get(key, 0.0)
    )
    rt = swarm_runtime.SwarmRuntime(MagicMock())
    view = swarm_routes._view(rt, ROOT, sb.read_events(ROOT))
    assert [w["title"] for w in view["workers"]] == ["w1"]
    assert view["chat_spend"]["facilitator"] == 1.5 and view["chat_spend"]["total"] == 1.5
    assert view["max_live_runs"] >= 1
