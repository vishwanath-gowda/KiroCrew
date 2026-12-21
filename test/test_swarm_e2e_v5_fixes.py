"""The fixes for the end-user (e2e) v5 parity reports.

The mail reader mounts Outlook read tools (or the dispatch says why it cannot); side
workers run on the chat's model and the orchestrator's model can be set; a member
turn billed after the run ends is settled into it; the orchestrator's own skill loads
ask no card; idle members wake the orchestrator.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from test_swarm_e2e_v1_fixes import _members, _usage
from test_swarm_guardrails import ROOT, _events, _run, _settle_dispatch, _start
from test_swarm_guardrails import env  # noqa: F401

from kiro_crew import swarm_board as sb
from kiro_crew import swarm_mode
from kiro_crew.dashboard import swarm_runtime as srt

OUTLOOK = "aws-outlook-mcp"


def _servers(monkeypatch: pytest.MonkeyPatch, entry: dict[str, Any] | None) -> None:
    from kiro_crew.agent_materialization import swarm_agents

    servers: dict[str, Any] = {"builder-mcp": {"command": "b"}}
    if entry is not None:
        servers[OUTLOOK] = entry
    monkeypatch.setattr(swarm_agents, "_person_servers", lambda: dict(servers))


# ── ruling 1: the mail reader reads, or the dispatch says why it cannot ──


def test_the_mail_reader_starts_outlook_with_only_the_read_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.agent_materialization import swarm_agents

    _servers(monkeypatch, {"command": "o", "disabledTools": ["calendar_view"]})
    assert swarm_agents.mail_reader_unavailable() == ""
    cfg = swarm_agents.mail_reader_config({"prompt": "p", "mcpServers": {}})
    entry = cfg["mcpServers"][OUTLOOK]
    assert "disabled" not in entry
    refs = sorted(t for t in cfg["tools"] if t.startswith(f"@{OUTLOOK}/"))
    assert refs == sorted(f"@{OUTLOOK}/{t}" for t in swarm_mode.MAIL_READ_TOOLS)
    for tool in ("email_send", "email_draft", "email_move", "email_reply", "email_forward"):
        assert tool in entry["disabledTools"] and f"@{OUTLOOK}/{tool}" not in cfg["tools"]
    for tool in swarm_mode.MAIL_READ_TOOLS:
        assert tool not in entry["disabledTools"]


@pytest.mark.parametrize(
    "entry,says",
    [
        ({"command": "o", "disabled": True}, "switched off on your MCP Servers page"),
        ({"command": "o", "disabled": True, "x-kirocrew-withheld": True}, "withheld by Kiro Crew"),
        (None, "no Outlook MCP server is configured"),
    ],
)
def test_a_dispatch_says_plainly_when_the_mail_reader_could_not_read(
    monkeypatch: pytest.MonkeyPatch, entry: dict[str, Any] | None, says: str
) -> None:
    from kiro_crew.agent_materialization import swarm_agents

    _servers(monkeypatch, entry)
    monkeypatch.setattr(swarm_mode, "swarm_root_of", lambda state, key: object())
    why = swarm_mode.scoped_worker_refusal(None, "root", swarm_mode.SWARM_MAIL_READER_AGENT)
    assert why.startswith("the mail reader was not opened:") and says in why
    # No worker that cannot read: a switched-off server is not mounted.
    assert OUTLOOK not in swarm_agents.mail_reader_config({"prompt": "p"})["mcpServers"]


def test_an_available_reader_refreshes_its_spec_at_dispatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.agent_materialization import swarm_agents

    _servers(monkeypatch, {"command": "o"})
    monkeypatch.setattr(swarm_mode, "swarm_root_of", lambda state, key: object())
    refreshed: list[bool] = []
    monkeypatch.setattr(swarm_agents, "refresh_mail_reader_spec", lambda: refreshed.append(True))
    assert swarm_mode.scoped_worker_refusal(None, "root", swarm_mode.SWARM_MAIL_READER_AGENT) == ""
    assert refreshed == [True]


# ── ruling 2: side workers on the chat's model; the orchestrator's model ─


def test_side_workers_default_to_the_chats_model_and_it_is_recorded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.dashboard.handlers import swarm as routes

    root = SimpleNamespace(key="chat-1", model="claude-haiku-5.5")
    state = SimpleNamespace(get_slot=lambda k: root if k == "chat-1" else None)
    monkeypatch.setattr(swarm_mode, "swarm_root_of", lambda st, k: root if k == "chat-1" else None)
    noted: list[str] = []

    async def note(st: Any, key: str, line: str) -> None:
        noted.append(line)

    monkeypatch.setattr(routes, "_note_decision", note)
    for agent in sorted(swarm_mode.SIDE_WORKER_AGENTS):
        assert _run(routes.side_worker_model(state, "chat-1", agent)) == "claude-haiku-5.5"
    assert len(noted) == 3 and all("the chat's model" in n for n in noted)
    assert _run(routes.side_worker_model(state, "dashboard_plain", "kirocrew-swarm-worker")) == ""
    # No pick of its own: the newest run's model.
    root.model = ""
    monkeypatch.setattr(sb, "run_states", lambda chat, home=None: {1: "accepted", 2: "running"})
    monkeypatch.setattr(
        sb,
        "read_events",
        lambda key, home=None: [{"kind": "brief", "brief": {"model": "claude-sonnet-5.5"}}],
    )
    monkeypatch.setattr(sb, "brief_of", lambda events: {"model": "claude-sonnet-5.5"})
    assert routes.chat_model(state, "chat-1") == "claude-sonnet-5.5"


def test_the_orchestrator_model_is_set_for_the_goal_and_recorded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aiohttp import web

    from kiro_crew.dashboard.chat_api import slot_model
    from kiro_crew.dashboard.handlers import swarm as routes

    slot = SimpleNamespace(key="chat-1", _app="")
    state = SimpleNamespace(get_slot=lambda k: slot)
    picked: list[str] = []

    async def switch(st: Any, s: Any, name: str, model: str, caller: Any) -> web.Response:
        picked.append(model)
        return web.json_response(
            {"error": "unknown model"} if model == "bad" else {"ok": True},
            status=400 if model == "bad" else 200,
        )

    monkeypatch.setattr(slot_model, "switch_slot_model", switch)
    noted: list[str] = []

    async def note(st: Any, key: str, line: str) -> None:
        noted.append(line)

    monkeypatch.setattr(routes, "_note_decision", note)
    assert _run(routes._set_orchestrator_model(state, "chat-1", "claude-sonnet-5.5")) is None
    assert noted == ["orchestrator model set to claude-sonnet-5.5 for the goal"]
    refused = _run(routes._set_orchestrator_model(state, "chat-1", "bad"))
    assert refused is not None and refused.status == 409 and len(noted) == 1


def test_status_shows_the_orchestrator_model(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from kiro_crew.dashboard.handlers import swarm as routes

    monkeypatch.setattr(routes, "_usage_total", lambda root: 0.0)
    monkeypatch.setattr(routes, "_workers", lambda root: [])
    _start(env, members_at_start=2, budget_credits=20)
    env["state"].slots[ROOT].model = "claude-sonnet-5.5"
    assert routes._view(env["rt"], ROOT, _events())["orchestrator_model"] == "claude-sonnet-5.5"


# ── ruling 3: a member turn billed after the end is the run's ────────────


def test_a_member_turn_billed_after_the_final_settle_is_added_to_the_run(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from kiro_crew.dashboard.handlers import swarm as routes

    rows = _usage(monkeypatch)
    _start(env, members_at_start=2, budget_credits=20)
    rt = env["rt"]
    _run(_settle_dispatch(rt))
    k1, k2 = _members(env)
    rows[k1] = [(env["clock"][0] + 1, 1.4764, 30.0)]
    _run(rt.finish(ROOT, sb.STATE_EXPIRED, "the time limit was reached", who=sb.KIRO_CREW))
    env["clock"][0] += srt.FINAL_SETTLE_DELAY_SECS + 1
    _run(rt.tick_root(ROOT))
    finals = [e for e in _events() if e.get("kind") == "spend" and e.get("final")]
    assert len(finals) == 1 and finals[0]["settled"] == pytest.approx(1.4764)
    # m2's card was withdrawn at expiry; its turn ran on and billed afterwards.
    rows[k2] = [(env["clock"][0] + 5, 0.5237, 14.6), (env["clock"][0] + 9, 0.1656, 3.0)]
    env["clock"][0] += srt.LATE_SETTLE_SECS + 1
    _run(rt._late_settle_tick())
    finals = [e for e in _events() if e.get("kind") == "spend" and e.get("final")]
    assert len(finals) == 2 and finals[-1].get("late") is True
    assert finals[-1]["settled"] == pytest.approx(1.4764 + 0.5237 + 0.1656)
    assert sum(routes._final_by(ROOT).values()) == pytest.approx(2.1657)
    view = sb.board_view(_events(), env["clock"][0])
    assert view["spend"]["settled"] == pytest.approx(2.1657)
    # Once only.
    _run(rt._late_settle_tick())
    assert len([e for e in _events() if e.get("kind") == "spend" and e.get("final")]) == 2


# ── ruling 4: the orchestrator's own skill load asks no card ─────────────


def test_the_orchestrators_own_skill_loads_need_no_card(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.dashboard import chat_runner as ta

    root = SimpleNamespace(key="chat-1")
    member = SimpleNamespace(key="m1")
    monkeypatch.setattr(swarm_mode, "slot_is_swarm_root", lambda slot: slot is root)
    monkeypatch.setattr(ta, "_operator_confirms_call", lambda state, event: False)

    def ev(server: str, tool: str, **params: Any) -> Any:
        return SimpleNamespace(mcp_server_name=server, tool_name=tool, raw_tool_params=params)

    for call in (
        ev("kirocrew-core", "skill_fetch", key="swarm-facilitator"),
        ev("kirocrew-core", "skill_search", query="swarm-facilitator"),
        ev("", "skill", name="swarm-facilitator"),
        ev("", "use_skill", name="swarm-facilitator"),
    ):
        assert ta._swarm_orchestrator_cleanup(None, root, call)
        assert not ta._swarm_orchestrator_cleanup(None, member, call)  # members still ask
    assert not ta._swarm_orchestrator_cleanup(None, root, ev("", "skill", name="other-skill"))
    # goal-conductor is Conductor mode's: its load takes the normal approval rule.
    assert not ta._swarm_orchestrator_cleanup(
        None, root, ev("", "use_skill", name="goal-conductor")
    )


# ── 5: idle members wake the orchestrator before expiry ──────────────────


def test_idle_members_with_no_proposal_wake_the_orchestrator_once(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    _usage(monkeypatch)
    _start(env, members_at_start=2, budget_credits=20)
    rt = env["rt"]
    _run(_settle_dispatch(rt))
    woke: list[str] = []

    async def wake(root: str, reason: str, *, urgent: bool = False) -> None:
        woke.append(reason)

    monkeypatch.setattr(rt, "wake_facilitator", wake)
    env["clock"][0] += srt.IDLE_WAKE_SECS - 5
    _run(rt.tick_root(ROOT))
    assert woke == []
    env["clock"][0] += 10
    _run(rt.tick_root(ROOT))
    assert len(woke) == 1 and "idle" in woke[0] and "no open proposal" in woke[0]
    env["clock"][0] += srt.IDLE_WAKE_SECS + 1
    _run(rt.tick_root(ROOT))
    assert len(woke) == 1
