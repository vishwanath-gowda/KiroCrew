"""Swarm mode's mail and post scope per session kind, and closing a goal.

Internal build on d7e841e: turning Outlook on mounted the whole Outlook server (send,
draft, move) on open members and plain swarm workers. Only the mail reader gets a mail
server, with the read tools; only the poster keeps a Slack post tool. A goal the person
closed with a blocked worker item still open kept a stale final total.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from test_swarm_e2e_v1_fixes import _members, _usage
from test_swarm_guardrails import ROOT, _run, _settle_dispatch, _start
from test_swarm_guardrails import env  # noqa: F401

from kiro_crew import swarm_board as sb
from kiro_crew import swarm_files, swarm_mode
from kiro_crew.dashboard import swarm_runtime as srt

OUTLOOK = "aws-outlook-mcp"
SLACK = "ai-community-slack-mcp"
PERSON = {
    OUTLOOK: {"command": "o"},
    "gmail-mcp": {"command": "g"},
    SLACK: {"command": "s", "disabledTools": ["lists_items_info"]},
    "builder-mcp": {"command": "b"},
}
STOCK = {
    "name": "kirocrew-worker",
    "prompt": "p",
    "tools": ["fs_write", f"@{OUTLOOK}", f"@{SLACK}", "@builder-mcp", "@kirocrew-work"],
    "allowedTools": [f"@{OUTLOOK}", f"@{SLACK}", "@builder-mcp", "@kirocrew-work/work_report"],
    "mcpServers": {
        **{k: dict(v) for k, v in PERSON.items()},
        "kirocrew-work": {"command": "w"},
    },
}


@pytest.fixture
def person(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.agent_materialization import swarm_agents

    monkeypatch.setattr(
        swarm_agents, "_person_servers", lambda: {k: dict(v) for k, v in PERSON.items()}
    )


def _no_mail(cfg: dict[str, Any]) -> None:
    for name in (OUTLOOK, "gmail-mcp"):
        assert name not in cfg["mcpServers"]
        for field in ("tools", "allowedTools"):
            assert not any(str(r).startswith(f"@{name}") for r in cfg.get(field) or [])


def _no_slack_writes(cfg: dict[str, Any], keep: tuple[str, ...] = ()) -> None:
    from kiro_crew.agent_materialization import swarm_agents

    entry = cfg["mcpServers"].get(SLACK)
    if entry is None:
        return
    for tool in swarm_agents.SLACK_WRITE_TOOLS:
        if tool in keep:
            assert tool not in entry["disabledTools"]
        else:
            assert tool in entry["disabledTools"]
    assert "lists_items_info" in entry["disabledTools"]  # the person's own disables stay


@pytest.mark.usefixtures("person")
def test_an_open_member_gets_no_mail_server_and_no_slack_writes() -> None:
    from kiro_crew.agent_materialization import swarm_agents

    cfg = swarm_agents.member_config(True)
    _no_mail(cfg)
    _no_slack_writes(cfg)
    assert "builder-mcp" in cfg["mcpServers"]
    named = swarm_agents.member_config(True, servers_only=(OUTLOOK, "builder-mcp"))
    _no_mail(named)
    assert OUTLOOK not in swarm_agents.person_server_names()


@pytest.mark.usefixtures("person")
def test_a_read_only_member_and_the_orchestrator_get_no_mail_server() -> None:
    from kiro_crew.agent_materialization import swarm_agents

    _no_mail(swarm_agents.member_config(False))
    fac = swarm_agents.facilitator_config()
    _no_mail(fac)
    assert SLACK not in fac["mcpServers"]


@pytest.mark.usefixtures("person")
def test_a_plain_swarm_worker_gets_no_mail_server_and_no_slack_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import agent as agent_mod
    from kiro_crew.agent_materialization import swarm_agents

    monkeypatch.setattr(agent_mod, "kiro_agents_dir_path", lambda: tmp_path)
    (tmp_path / "kirocrew-worker.json").write_text(json.dumps(STOCK))
    swarm_agents.install_swarm_worker()
    worker = json.loads((tmp_path / "kirocrew-swarm-worker.json").read_text())
    _no_mail(worker)
    _no_slack_writes(worker)
    # Conductor mode's stock worker is untouched.
    assert json.loads((tmp_path / "kirocrew-worker.json").read_text()) == STOCK


@pytest.mark.usefixtures("person")
def test_only_the_poster_keeps_post_message_and_only_the_reader_gets_mail() -> None:
    from kiro_crew.agent_materialization import swarm_agents

    poster = swarm_agents.poster_config(STOCK)
    _no_mail(poster)
    _no_slack_writes(poster, keep=("post_message",))
    reader = swarm_agents.mail_reader_config(STOCK)
    assert set(reader["mcpServers"]) == {"kirocrew-work", OUTLOOK}
    assert sorted(t for t in reader["tools"] if t.startswith(f"@{OUTLOOK}/")) == sorted(
        f"@{OUTLOOK}/{t}" for t in swarm_mode.MAIL_READ_TOOLS
    )
    assert SLACK not in reader["mcpServers"]


# ── closing the goal closes what is still open ───────────────────────────


def test_closing_the_goal_abandons_open_items_closes_requests_and_writes_the_total(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path  # noqa: F811
) -> None:
    from kiro_crew.dashboard.handlers import swarm as routes
    from kiro_crew.dashboard.handlers import work_ledger as ledger_routes

    rows = _usage(monkeypatch)
    run_root = tmp_path / "ws" / "swarm-runs" / ROOT / "run-1"
    monkeypatch.setattr(routes, "_run_files_root", lambda state, key: str(run_root))
    monkeypatch.setattr(routes, "_usage_total", lambda root: 0.3298)
    monkeypatch.setattr(routes, "_workers", lambda root: [{"spend": 0.1036}])
    _start(env, members_at_start=2, budget_credits=20)
    rt = env["rt"]
    _run(_settle_dispatch(rt))
    k1, _ = _members(env)
    rows[k1] = [(env["clock"][0] + 1, 0.0741, 30.0)]
    _run(rt.finish(ROOT, sb.STATE_STOPPED, "person", who=sb.PERSON))
    env["clock"][0] += srt.FINAL_SETTLE_DELAY_SECS + 1
    _run(rt.tick_root(ROOT))
    # A blocked worker item is still open, and so is a person request.
    open_items = [SimpleNamespace(item_id="it_112746b5", state="open")]
    monkeypatch.setattr(ledger_routes, "has_own_ledger", lambda key: True)
    monkeypatch.setattr(ledger_routes, "list_own_items", lambda key, **kw: list(open_items))
    monkeypatch.setattr(ledger_routes, "_acting_unit", lambda *a, **k: ("unit-1", None))
    closes: list[dict[str, Any]] = []

    async def record(
        state: Any, key: str, unit: str, action: str, cleaned: dict[str, Any], **kw: Any
    ) -> web.Response:
        closes.append(dict(cleaned, action=action))
        open_items.clear()
        return web.json_response({"ok": True})

    monkeypatch.setattr(ledger_routes, "_record_conductor_write", record)
    swarm_files.open_request(
        run_root, what="confirm", owner="the person", due="", unblocks="x", now=0.0
    )
    # While the item is open no final total is due.
    assert _run(routes.note_final_goal_total(env["state"], rt, ROOT)) == ""
    out = _run(routes.close_goal(env["state"], rt, ROOT, "the person said the goal is done"))
    line = out.pop("total_line")
    assert out == {"items": ["it_112746b5"], "requests": ["R-001"], "refused": "", "stopped": []}
    assert line.startswith("final goal total")
    assert closes == [
        {
            "action": "close",
            "item_id": "it_112746b5",
            "state": "abandoned",
            "decision": "The goal was closed: the person said the goal is done",
        }
    ]
    assert [r["state"] for r in swarm_files.read_requests(run_root)] == ["closed"]
    decisions = (run_root.parent / "notes" / "decisions.md").read_text()
    finals = [ln for ln in decisions.splitlines() if "final goal total" in ln]
    route = routes._view(rt, ROOT, sb.read_events(ROOT))["chat_spend"]
    assert len(finals) == 1 and f"final goal total {route['total']:g} credits" in finals[0]
    assert route["total"] == pytest.approx(0.5075)
    assert "goal closed: the person said the goal is done" in decisions
    assert rt._goal_watch[ROOT] == 0.0  # rewritten again after this turn settles


def test_closing_the_goal_stops_the_abandoned_workers_turn_and_waits_for_its_bill(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path  # noqa: F811
) -> None:
    # Build on b9a7ee4: the abandoned worker's turn ran on and billed 7 minutes
    # later; decisions.md stayed at 0.3961 while chat_spend.total became 0.505.
    from kiro_crew.dashboard import chat_handlers
    from kiro_crew.dashboard.handlers import swarm as routes
    from kiro_crew.dashboard.handlers import work_ledger as ledger_routes

    rows = _usage(monkeypatch)
    run_root = tmp_path / "ws" / "swarm-runs" / ROOT / "run-1"
    monkeypatch.setattr(routes, "_run_files_root", lambda state, key: str(run_root))
    monkeypatch.setattr(routes, "_usage_total", lambda root: 0.3)
    worker_spend = {"v": 0.0222}
    monkeypatch.setattr(routes, "_workers", lambda root: [{"spend": worker_spend["v"]}])
    _start(env, members_at_start=2, budget_credits=20)
    rt = env["rt"]
    _run(_settle_dispatch(rt))
    k1, _ = _members(env)
    rows[k1] = [(env["clock"][0] + 1, 0.0739, 30.0)]
    _run(rt.finish(ROOT, sb.STATE_STOPPED, "person", who=sb.PERSON))
    env["clock"][0] += srt.FINAL_SETTLE_DELAY_SECS + 1
    _run(rt.tick_root(ROOT))
    worker = SimpleNamespace(key="dashboard_worker_9", running=True)
    env["state"].slots[worker.key] = worker
    open_items = [SimpleNamespace(item_id="it_9", state="open", worker_session_key=worker.key)]
    monkeypatch.setattr(ledger_routes, "has_own_ledger", lambda key: True)
    monkeypatch.setattr(ledger_routes, "list_own_items", lambda key, **kw: list(open_items))
    monkeypatch.setattr(ledger_routes, "_acting_unit", lambda *a, **k: ("unit-1", None))

    async def record(
        state: Any, key: str, unit: str, action: str, cleaned: dict[str, Any], **kw: Any
    ) -> web.Response:
        open_items.clear()
        return web.json_response({"ok": True})

    monkeypatch.setattr(ledger_routes, "_record_conductor_write", record)
    stops: list[str] = []

    async def stop_slot_turn(state: Any, slot: Any, **kw: Any) -> None:
        stops.append(slot.key)  # the stop is asked for; the turn ends a while later

    monkeypatch.setattr(chat_handlers, "stop_slot_turn", stop_slot_turn)
    out = _run(routes.close_goal(env["state"], rt, ROOT, "done"))
    assert out["stopped"] == [worker.key] and stops == [worker.key]
    decisions = run_root.parent / "notes" / "decisions.md"

    def final() -> list[str]:
        return [ln for ln in decisions.read_text().splitlines() if "final goal total" in ln]

    assert len(final()) == 1 and "final goal total 0.3961 credits" in final()[0]
    # The worker's turn is still running: the total is not settled yet.
    for _ in range(3):
        env["clock"][0] += srt.GOAL_CLOSE_SETTLE_SECS + 1
        _run(rt._goal_close_tick())
    assert "final goal total 0.3961 credits" in final()[0]
    # Its turn ends and its bill lands; after the settle the one line is rewritten.
    worker.running = False
    worker_spend["v"] = 0.1311
    _run(rt._goal_close_tick())
    env["clock"][0] += srt.GOAL_CLOSE_SETTLE_SECS + 1
    _run(rt._goal_close_tick())
    route = routes._view(rt, ROOT, sb.read_events(ROOT))["chat_spend"]
    assert route["total"] == pytest.approx(0.505)
    assert len(final()) == 1 and "final goal total 0.505 credits" in final()[0]
