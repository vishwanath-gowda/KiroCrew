"""A Swarm mode orchestrator's cron wakes: added, listed and removed, landing in its chat.

The real ``POST /api/crons/tools`` route runs the tool against a real ``DashboardState``
and ``CronService`` (only the caller's transport attestation is stubbed, as
``test_cron_tool_chat_folder`` does). A Swarm mode root may add a wake (name, message,
schedule), list and remove its own, and nothing else; the job it adds is a reminder.
``swarm_mode.deliver_wake`` then delivers that job's message into the root's own chat
as a cron turn, and leaves every other job to the ordinary reminder delivery.
"""

from __future__ import annotations

from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

from kiro_crew import member_memory_auth, swarm_mode
from kiro_crew.config.loader import config_dir
from kiro_crew.cron import CronService
from kiro_crew.dashboard import session_deliver
from kiro_crew.dashboard.handlers import cron
from kiro_crew.dashboard.state_parts.chat_slot import _ChatSlot

pytestmark = pytest.mark.asyncio

ROOT = "swarmroot"
PLAIN = "plainchat"
_WAKE = {"name": "daily", "message": "Read swarm_status and report.", "every": 3600}


@pytest.fixture
def state(tmp_path, monkeypatch: pytest.MonkeyPatch):
    async def _store(request: web.Request, state: object, operation: str):  # type: ignore[no-untyped-def]
        return "", None

    monkeypatch.setattr(cron, "resolve_lesson_memory_store", _store)
    monkeypatch.setattr(
        member_memory_auth,
        "memory_request_identity",
        lambda request: (request.headers.get("X-Session-Key", ""), True),
    )
    built = _make_state(tmp_path / "log")
    built.crons = CronService(base_dir=config_dir())
    root = _ChatSlot(ROOT)
    root.agent = swarm_mode.SWARM_AGENT
    root.agent_kind = "template"
    built._slots[ROOT] = root
    built._slots[PLAIN] = _ChatSlot(PLAIN)
    return built


async def _tool(state, name: str, arguments: dict[str, Any], key: str = ROOT) -> str:  # type: ignore[no-untyped-def]
    @web.middleware
    async def _internal(request: web.Request, handler):  # type: ignore[no-untyped-def]
        request["internal_auth"] = True
        return await handler(request)

    app = web.Application(middlewares=[_internal])
    app["state"] = state
    app.router.add_post("/api/crons/tools", cron.api_cron_tools)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/api/crons/tools",
            json={"name": name, "arguments": arguments},
            headers={"X-Session-Key": key},
        )
        assert resp.status == 200, await resp.text()
        return str((await resp.json())["result"])


def _jobs() -> list:
    return CronService(base_dir=config_dir()).list_jobs(include_disabled=True)


async def test_the_root_adds_lists_and_removes_a_wake_that_is_a_reminder(state) -> None:
    added = await _tool(state, "cron_add", _WAKE)
    assert added.startswith("Added job: "), added
    [job] = _jobs()
    assert job.notify_only is True
    assert job.session_key == ROOT
    assert "daily" in await _tool(state, "cron_list", {})
    removed = await _tool(state, "cron_remove", {"job_id": job.id})
    assert "Error" not in removed, removed
    assert _jobs() == []


@pytest.mark.parametrize(
    "name,arguments",
    [
        ("cron_add", {**_WAKE, "script": "/tmp/x.py:main"}),
        ("cron_add", {**_WAKE, "command": "echo hi"}),
        ("cron_add", {**_WAKE, "agent": "kirocrew"}),
        ("cron_add", {**_WAKE, "channel": "slack:C1"}),
        ("cron_add", {**_WAKE, "notify_only": False}),
        ("cron_update", {"job_id": "x", "message": "m"}),
        ("cron_trigger", {"job_id": "x"}),
        ("cron_remove_all", {}),
    ],
)
async def test_the_root_may_not_go_past_a_wake(state, name: str, arguments: dict) -> None:
    result = await _tool(state, name, arguments)
    assert result.startswith("Error: ") and "Swarm mode chat" in result, result
    assert _jobs() == []


async def test_another_chat_keeps_its_cron_as_before(state) -> None:
    added = await _tool(state, "cron_add", {**_WAKE, "notify_only": False}, key=PLAIN)
    assert added.startswith("Added job: "), added
    [job] = _jobs()
    assert job.notify_only is not True


async def test_a_wake_reaches_the_swarm_root_and_no_other_job_is_taken(
    state, monkeypatch: pytest.MonkeyPatch
) -> None:
    delivered: list[tuple[str, str, str]] = []

    async def deliver(st, slot, text, origin, **kw):  # type: ignore[no-untyped-def]
        delivered.append((slot.key, text, origin.kind))
        return "queued"

    monkeypatch.setattr(session_deliver, "deliver", deliver)
    await _tool(state, "cron_add", _WAKE)
    [job] = _jobs()
    assert await swarm_mode.deliver_wake(state, job, "Read swarm_status and report.") is True
    [(key, text, kind)] = delivered
    assert key == ROOT and kind == session_deliver.ORIGIN_CRON
    assert "Read swarm_status and report." in text and '"daily"' in text
    job.session_key = PLAIN
    assert await swarm_mode.deliver_wake(state, job, "x") is False
    job.session_key = ""
    assert await swarm_mode.deliver_wake(state, job, "x") is False
    assert len(delivered) == 1


def test_the_refusal_names_only_the_three_verbs() -> None:
    assert swarm_mode.orchestrator_cron_refusal("cron_add", dict(_WAKE)) == ""
    assert swarm_mode.orchestrator_cron_refusal("cron_list", {}) == ""
    assert swarm_mode.orchestrator_cron_refusal("cron_remove", {"job_id": "a"}) == ""
    assert "refused: model" in swarm_mode.orchestrator_cron_refusal(
        "cron_add", {**_WAKE, "model": "m"}
    )
