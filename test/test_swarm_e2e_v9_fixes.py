"""The fixes for the end-user (e2e) v9 parity reports.

GPT M5: the orchestrator gave the mail reader a human_approval bar, and a
one-message day stopped on a person ask nobody planned. GPT N1: worker_capabilities
said the mail reader might lack email_subject_search. Grok nit: a duplicate request
was closed as answered in the chat.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from test_swarm_e2e_v7_fixes import plan_env  # noqa: F401
from test_swarm_guardrails import env  # noqa: F401
from test_swarm_internal_b62_fixes import _report, _reported

from kiro_crew import swarm_files, swarm_mode

HUMAN = {"kind": "human_approval"}


def _refusal(resp: Any) -> dict[str, Any]:
    assert resp is not None and resp.status == 409
    return json.loads(resp.body)


def test_an_unplanned_person_gate_on_a_worker_is_refused_with_a_file_bar(
    plan_env: dict[str, Any],  # noqa: F811
) -> None:
    pe = plan_env
    routes, rt, chat = pe["routes"], pe["rt"], pe["chat"]

    def dispatch(title: str, acceptance: Any) -> Any:
        return asyncio.run(
            routes.dispatch_plan_refusal(pe["state"], chat, title, acceptance=acceptance)
        )

    # No plan: refused, naming the file bar to use instead.
    body = _refusal(dispatch("M1: mail counts", HUMAN))
    want = str(pe["notes"] / "workers" / "m1-mail-counts.md")
    assert body["code"] == "unplanned_person_gate" and want in body["error"]
    assert dispatch("M1: mail counts", {"kind": "file", "path": want}) is None
    # A plan step the goal marks as the person's may gate on the person.
    steps = [
        {"id": "M1", "title": "mail counts"},
        {"id": "P1", "title": "person approves the counts", "person": True},
    ]
    assert asyncio.run(routes._keep_steps(pe["state"], rt, chat, steps, None)) == ""
    assert _refusal(dispatch("M1: mail counts", HUMAN))["code"] == "unplanned_person_gate"
    assert dispatch("M1: mail counts", {"kind": "file", "path": want}) is None


def test_conductor_mode_human_approval_items_are_unchanged(
    plan_env: dict[str, Any],  # noqa: F811
) -> None:
    routes = plan_env["routes"]
    out = asyncio.run(
        routes.dispatch_plan_refusal(
            plan_env["state"], "dashboard_conductor", "x", acceptance=HUMAN
        )
    )
    assert out is None


def test_kiro_crew_writes_the_workers_done_report_for_its_file_bar(
    plan_env: dict[str, Any],  # noqa: F811
) -> None:
    pe = plan_env
    rt, chat, routes = pe["rt"], pe["chat"], pe["routes"]
    rt.watch_ledger(chat)
    done = _report("i1", "M1: mail counts", "done", "t1")
    asyncio.run(_reported(rt, chat, done, "w-i1"))
    path = routes.worker_output_path(pe["notes"], "M1: mail counts")
    text = path.read_text()
    assert "status: done" in text and "Which folder should I count" in text


# ── N1: a scoped worker's tools, from its own spec ───────────────────────


def test_capabilities_of_the_mail_reader_report_its_relay_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.agent_materialization import swarm_agents
    from kiro_crew.dashboard.handlers import worker_capabilities as wc

    monkeypatch.setattr(
        swarm_agents, "_person_servers", lambda: {"aws-outlook-mcp": {"command": "o"}}
    )
    spec = swarm_agents.mail_reader_config({"prompt": "p", "mcpServers": {}})
    agent = swarm_mode.SWARM_MAIL_READER_AGENT
    got = wc.scoped_tools_answer(agent, spec, "subject")
    assert got["worker_has"] is True
    assert got["matches"] == ["aws-outlook-mcp/email_subject_search"]
    assert "aws-outlook-mcp/email_read" not in got["tools"]
    assert not wc.scoped_tools_answer(agent, spec, "email_read")["worker_has"]
    # Every other agent keeps the catalog's answer.
    assert wc.scoped_tools_answer("kirocrew-worker", spec, "subject") == {}


# ── Grok nit: a request's answer names its real source ───────────────────


def test_a_duplicate_request_closes_as_the_duplicate_and_status_answers_say_so(
    plan_env: dict[str, Any],  # noqa: F811
) -> None:
    pe = plan_env
    routes, rt, chat = pe["routes"], pe["rt"], pe["chat"]
    files = str(pe["notes"].parent / "run-1")
    for _ in range(2):
        swarm_files.open_request(
            files, what="Pick a colour", owner="p", due="", unblocks="C", now=1.0
        )
    swarm_files.open_request(files, what="Pick a size", owner="p", due="", unblocks="D", now=1.0)
    swarm_files.close_request(files, "R-001", answer="blue", by="the person", now=2.0)

    def answer(**body: Any) -> dict[str, Any]:
        resp = asyncio.run(
            routes._facilitator_request(pe["state"], rt, chat, {"action": "answer", **body})
        )
        return json.loads(resp.body)["request"]

    dup = answer(id="R-002", answer="blue")
    assert dup["closed_by"] == "duplicate of R-001" and dup["state"] == "duplicate"
    size = answer(id="R-003", answer="large", source="status")
    assert size["closed_by"] == "the person (on Status)" and size["state"] == "answered"


# ── N31 / N33: after a raise only the voter resumes, with the raise's words ──


def test_after_a_raise_only_the_voter_owing_a_read_resumes(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from test_swarm_e2e_v1_fixes import _members, _usage
    from test_swarm_e2e_v8_fixes import _post, _two_joined
    from test_swarm_guardrails import ROOT, _events, _run

    from kiro_crew import swarm_board as sb
    from kiro_crew import swarm_hold

    _usage(monkeypatch)
    rt = _two_joined(env, evidence="lines")
    k1, k2 = _members(env)
    # Round 9's board: m1's proposal cites ranges; m2 endorsed but has not read them.
    _post("m1", "finding", finding="close", text="draft")
    p1 = _post("m1", "propose", text="d", cites={"close": 1}, citations=["a.md:1-5", "b.md:7-9"])
    _post("m2", "endorse", proposal=p1["proposal"])
    now = env["clock"][0]
    assert sb.evaluate_proposals(_events(), now)[p1["proposal"]]["status"] == "evidence_missing"
    assert rt.work_left(_events(), now) == {k2}
    sent: list[tuple[str, str]] = []

    async def deliver(root: str, key: str, text: str, *, seed: bool = False) -> bool:
        sent.append((key, text))
        return True

    monkeypatch.setattr(rt, "_deliver", deliver)
    # m2's cite_read of m1's own proposal does not wake m1.
    written = _post("m2", "cite_read", proposal=p1["proposal"], path="a.md", lines="1-5")
    _run(rt.after_write(ROOT, written, _events()))
    assert all(k != k1 for k, _ in sent)
    # The raise: the author (stopped by the hold) is not resumed; the voter is, and
    # is told of the raise, not of an earlier release (N33).
    swarm_hold.add_reason(ROOT, swarm_hold.REASON_BUDGET, [k1, k2])
    swarm_hold.owe_turn(ROOT, k1)
    swarm_hold.add_pending(
        ROOT, k2, "the budget hold is released: settled 22.69 of 28; keep working"
    )
    sb.system(ROOT, "budget_reached")
    from kiro_crew.dashboard.handlers import crew_pause

    handed: list[str] = []

    async def hand_back(state: Any, member: str, **k: Any) -> str:
        handed.append(member)
        return "continued"

    monkeypatch.setattr(crew_pause, "_hand_back", hand_back)
    sent.clear()
    out = _run(rt.raise_budget(ROOT, 60.0))
    assert out["ok"], out
    assert handed == [] and [k for k, _ in sent] == [k2]
    assert "raised from 40 to 60" in sent[0][1] and "released: settled 22.69" not in sent[0][1]
    assert not (swarm_hold.record(ROOT) or {}).get("owed")
