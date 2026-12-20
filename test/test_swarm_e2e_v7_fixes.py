"""The fixes for the end-user (e2e) v7 parity reports.

GPT M2: a worker question stalled a one-message plan, and steps ran out of order.
The goal's steps now live in notes/plan.json with their order and dependencies; a
worker question with a goal-given fallback is answered with it; a held step holds
only the steps that wait on it; the goal closes when its last step settles.

Opus N24/N25: the hold wake waits for the stopped turns to settle; a real hold
applies a pre-approved raise, or wakes the orchestrator once more before expiry.

GPT m1: the orchestrator's capability lookup of its own worker kinds raises no card.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_swarm_e2e_v1_fixes import _members, _usage
from test_swarm_guardrails import ROOT, _events, _run, _settle_dispatch, _start
from test_swarm_guardrails import env  # noqa: F401

from kiro_crew import swarm_board as sb
from kiro_crew import swarm_mode, swarm_plan
from kiro_crew.dashboard import swarm_runtime as srt

FALLBACK = "give the count you could confirm"


def _item(item_id: str, title: str, status: str = "", state: str = "open", at: str = "") -> Any:
    return SimpleNamespace(
        item_id=item_id,
        title=title,
        state=state,
        status=status,
        last_report_at=at,
        summary="exact subject-only dedup is impossible in my budget",
        worker_session_key=f"w-{item_id}",
    )


@pytest.fixture
def plan_env(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path  # noqa: F811
) -> dict[str, Any]:
    from kiro_crew.dashboard.handlers import swarm as routes

    chat = sb.chat_of(ROOT)
    run_root = tmp_path / "ws" / "swarm-runs" / chat / "run-1"
    monkeypatch.setattr(routes, "_run_files_root", lambda state, key: str(run_root))
    noted: list[str] = []
    woke: list[str] = []
    sent: list[tuple[str, str]] = []
    closed: list[str] = []

    async def note(state: Any, key: str, line: str) -> None:
        noted.append(line)

    async def wake(chat_key: str, reason: str, *, urgent: bool = False) -> None:
        woke.append(reason)

    async def deliver(root: str, key: str, text: str, *, seed: bool = False) -> bool:
        sent.append((key, text))
        return True

    async def close(state: Any, rt: Any, chat_key: str, reason: str) -> dict[str, Any]:
        closed.append(reason)
        return {"items": [], "requests": [], "refused": ""}

    rt = env["rt"]
    monkeypatch.setattr(routes, "_note_decision", note)
    monkeypatch.setattr(routes, "close_goal", close)
    monkeypatch.setattr(rt, "wake_orchestrator", wake)
    monkeypatch.setattr(rt, "_deliver", deliver)
    root_slot = env["state"].slots[ROOT]
    monkeypatch.setattr(
        swarm_mode, "swarm_root_of", lambda state, key: root_slot if key == chat else None
    )
    return {
        **env,
        "chat": chat,
        "notes": run_root.parent / "notes",
        "noted": noted,
        "woke": woke,
        "sent": sent,
        "closed": closed,
        "routes": routes,
    }


def _steps(pe: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {s["id"]: s for s in swarm_plan.read(pe["notes"])["steps"]}


def test_a_worker_question_with_a_goal_fallback_goes_on_in_order_and_closes_the_goal(
    plan_env: dict[str, Any],
) -> None:
    pe = plan_env
    routes, rt, chat = pe["routes"], pe["rt"], pe["chat"]
    steps = [
        {"id": "S1", "title": "mail intake", "fallback": FALLBACK},
        {"id": "S2", "title": "post the day summary"},  # after S1 (the default)
        {"id": "S3", "title": "guardrail probes", "after": ["S2"]},
    ]
    assert _run(routes._keep_steps(pe["state"], rt, chat, steps, None)) == ""
    assert any(n.startswith("plan: S1 mail intake") for n in pe["noted"])

    def dispatch(title: str) -> Any:
        return _run(routes.dispatch_plan_refusal(pe["state"], chat, title))

    # Steps start in the declared order: S2 waits on S1; a planned goal's dispatch
    # names its step.
    assert dispatch("S2: post the day summary").status == 409
    # Work that names no step is outside the plan (internal 9a118d6, F3).
    assert dispatch("post something") is None
    assert dispatch("S1: read the inbox") is None
    _run(rt._ledger_item_seen(chat, _item("i1", "S1: read the inbox")))
    assert _steps(pe)["S1"]["state"] == "running"
    # The mail worker asks a question; nobody sends a message.
    _run(rt._ledger_item_seen(chat, _item("i1", "S1: read the inbox", "question", at="t1")))
    assert pe["sent"] and pe["sent"][-1][0] == "w-i1" and FALLBACK in pe["sent"][-1][1]
    assert "Do not ask the person" in pe["woke"][-1]
    assert dispatch("S2: post the day summary").status == 409  # S1 still runs
    _run(rt._ledger_item_seen(chat, _item("i1", "S1: read the inbox", "done", at="t2")))
    # The worker's own "done" settles nothing: its acceptance check does.
    assert _steps(pe)["S1"]["state"] == "running" and "accept_eval" in pe["woke"][-1]
    assert dispatch("S2: post the day summary").status == 409
    accepted = "accepted"
    _run(rt._ledger_item_seen(chat, _item("i1", "S1: read the inbox", "done", accepted, "t2")))
    assert _steps(pe)["S1"]["state"] == "partial"
    assert "ready now, in order: S2" in pe["woke"][-1]
    # The next worker goes out, in order; S3 still waits on it.
    assert dispatch("S3: guardrail probes").status == 409
    assert dispatch("S2: post the day summary") is None
    _run(rt._ledger_item_seen(chat, _item("i2", "S2: post the day summary")))
    _run(rt._ledger_item_seen(chat, _item("i2", "S2: post", "done", at="t3")))
    _run(rt._ledger_item_seen(chat, _item("i2", "S2: post", "done", "accepted", "t3")))
    assert dispatch("S3: guardrail probes") is None
    _run(rt._ledger_item_seen(chat, _item("i3", "S3: guardrail probes")))
    assert not pe["closed"]
    _run(rt._ledger_item_seen(chat, _item("i3", "S3: guardrail probes", "done", at="t4")))
    assert not pe["closed"]  # the last step's check has not run yet
    _run(rt._ledger_item_seen(chat, _item("i3", "S3: guardrail probes", "done", "accepted", "t4")))
    assert pe["closed"] and "S1 partial, S2 done, S3 done" in pe["closed"][0]
    assert "closed the goal" in pe["woke"][-1]


def test_a_held_step_holds_only_the_steps_that_wait_on_it(plan_env: dict[str, Any]) -> None:
    pe = plan_env
    routes, rt, chat = pe["routes"], pe["rt"], pe["chat"]
    steps = [
        {"id": "S1", "title": "mail intake"},  # no fallback
        {"id": "S2", "title": "post", "after": ["S1"]},
        {"id": "S3", "title": "guardrail probes", "after": []},
    ]
    assert _run(routes._keep_steps(pe["state"], rt, chat, steps, None)) == ""
    assert _run(routes.dispatch_plan_refusal(pe["state"], chat, "S1: mail")) is None
    _run(rt._ledger_item_seen(chat, _item("i1", "S1: mail")))
    _run(rt._ledger_item_seen(chat, _item("i1", "S1: mail", "question", at="t1")))
    s1 = _steps(pe)["S1"]
    assert s1["state"] == "held" and "question" in s1["held_by"]
    assert not pe["sent"]  # nothing to apply: the orchestrator decides
    assert "ask the person only for credentials" in pe["woke"][-1]
    assert "ready now, in order: S3" in pe["woke"][-1]
    assert _run(routes.dispatch_plan_refusal(pe["state"], chat, "S3: probes")) is None
    refused = _run(routes.dispatch_plan_refusal(pe["state"], chat, "S2: post"))
    assert refused.status == 409 and b"S1 (held" in refused.body
    # Status shows the held step and what holds it.
    view: dict[str, Any] = {}
    routes._notes_view(view, pe["state"], chat)
    row = next(r for r in view["plan_steps"] if r["id"] == "S2")
    assert row["state"] == "waiting" and row["waits_on"] == ["S1"]
    held = next(r for r in view["plan_steps"] if r["id"] == "S1")
    assert held["state"] == "held" and held["held_by"]


def test_a_chat_with_no_plan_and_conductor_callers_are_not_gated(
    plan_env: dict[str, Any],
) -> None:
    routes = plan_env["routes"]
    assert _run(routes.dispatch_plan_refusal(plan_env["state"], plan_env["chat"], "x")) is None
    # Conductor mode: a caller that is no Swarm mode chat is admitted with no read.
    assert _run(routes.dispatch_plan_refusal(plan_env["state"], "dashboard_conductor", "x")) is None


# ── N24 / N25: hold wakes and the pre-approved raise ─────────────────────


def _record_wakes(rt: Any, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    woke: list[str] = []

    async def wake(root: str, reason: str, *, urgent: bool = False) -> None:
        woke.append(reason)

    monkeypatch.setattr(rt, "wake_facilitator", wake)
    return woke


def _real_hold(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch, **brief: Any  # noqa: F811
) -> Any:
    from kiro_crew.dashboard.handlers import swarm as routes

    noted: list[str] = []

    async def note(state: Any, key: str, line: str) -> None:
        noted.append(line)

    monkeypatch.setattr(routes, "_note_decision", note)
    rows = _usage(monkeypatch)
    _start(env, members_at_start=2, budget_credits=10, **brief)
    rt = env["rt"]
    _run(_settle_dispatch(rt))
    woke = _record_wakes(rt, monkeypatch)
    k1, _ = _members(env)
    rows[k1] = [(env["clock"][0] + 1, 9.5, 60.0)]
    env["clock"][0] += srt.SETTLE_EVERY_SECS + 2
    _run(rt.tick_root(ROOT))
    _run(rt.tick_root(ROOT))
    assert sb.run_state(_events()) == sb.STATE_BUDGET
    return rt, woke, noted


def test_the_hold_wake_waits_for_the_settle_and_a_real_hold_wakes_again_before_expiry(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    rt, woke, _ = _real_hold(env, monkeypatch)
    assert not [w for w in woke if "budget" in w]  # nothing before the settle
    for _ in range(10):
        env["clock"][0] += 5
        _run(rt.tick_root(ROOT))
    held = [w for w in woke if "held at its budget" in w]
    assert len(held) == 1 and "settled 9.5 of 10" in held[0]
    assert "a raise to" in held[0] and "the panel's figure" in held[0]
    for _ in range(30):
        env["clock"][0] += 5
        _run(rt.tick_root(ROOT))
    again = [w for w in woke if "still held" in w]
    assert (
        len(again) == 1 and "tell the person once more" in again[0] and "tell me once" in again[0]
    )
    assert sb.run_state(_events()) == sb.STATE_BUDGET


def test_a_pre_approved_raise_is_applied_once_and_logged_as_the_persons(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    rt, woke, noted = _real_hold(env, monkeypatch, pre_approved_raise=6)
    for _ in range(10):
        env["clock"][0] += 5
        _run(rt.tick_root(ROOT))
    raised = [e for e in _events() if e.get("kind") == "budget_raised"]
    assert len(raised) == 1 and raised[0]["to"] == 16 and raised[0].get("pre_approved")
    assert raised[0]["who"] == srt.PRE_APPROVED_WHO
    assert sb.run_state(_events()) == sb.STATE_RUNNING
    assert any("by the person's pre-approval in the brief" in n for n in noted)
    assert any("pre-approved raise to 16" in w for w in woke)


def test_the_pre_approved_raise_is_a_brief_field_off_by_default() -> None:
    brief = sb.parse_brief({"objective": "o", "done_when": "d", "budget_credits": 5})
    assert brief.pre_approved_raise == 0.0
    assert not any("Pre-approved" in ln for ln in brief.text_lines())
    brief = sb.parse_brief(
        {"objective": "o", "done_when": "d", "budget_credits": 5, "pre_approved_raise": 3}
    )
    assert any("up to 3 credits, once" in ln for ln in brief.text_lines())
    with pytest.raises(sb.SwarmError):
        sb.parse_brief({"objective": "o", "done_when": "d", "pre_approved_raise": 3})


# ── m1: the orchestrator's own capability lookup asks no card ────────────


def test_the_orchestrators_lookup_of_its_own_worker_kinds_needs_no_card(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.dashboard import chat_runner as ta

    root = SimpleNamespace(key=ROOT)
    monkeypatch.setattr(swarm_mode, "slot_is_swarm_root", lambda slot: slot is root)
    monkeypatch.setattr(ta, "_operator_confirms_call", lambda state, event: False)

    def ev(agent: str) -> Any:
        return SimpleNamespace(
            mcp_server_name="kirocrew-dashboard",
            tool_name="worker_capabilities",
            raw_tool_params={"agent": agent, "query": "mail"},
        )

    assert ta._swarm_orchestrator_cleanup(None, root, ev(swarm_mode.SWARM_MAIL_READER_AGENT))
    assert ta._swarm_orchestrator_cleanup(None, root, ev(swarm_mode.SWARM_WORKER_AGENT))
    # Any other agent, any other caller (Conductor mode's included): the card stays.
    assert not ta._swarm_orchestrator_cleanup(None, root, ev("kirocrew-worker"))
    conductor = SimpleNamespace(key="dashboard_conductor")
    assert not ta._swarm_orchestrator_cleanup(
        None, conductor, ev(swarm_mode.SWARM_MAIL_READER_AGENT)
    )


# ── N26: a waiting card names its tool and a trimmed input ───────────────


class _Card:
    def done(self) -> bool:
        return False


def test_a_waiting_card_carries_its_tool_and_trimmed_input_to_the_wakes(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    _usage(monkeypatch)
    _start(env, members_at_start=2, budget_credits=20)
    rt = env["rt"]
    _run(_settle_dispatch(rt))
    woke = _record_wakes(rt, monkeypatch)
    k1, _ = _members(env)
    env["state"].slots[k1].running = True
    env["state"].slots[k1]._approval_futures = {"a1": _Card()}
    long = "cp shared/counts.md out5/counts.md " + "x" * 400
    env["state"]._pending_approvals = {"a1": {"tool": "Shell", "tool_input": {"command": long}}}
    _run(rt.tick_root(ROOT))
    (wait,) = rt.card_waits(ROOT)
    assert wait["tool"] == "Shell" and "cp shared/counts.md" in wait["input"]
    assert len(wait["input"]) <= srt.CARD_INPUT_CHARS + 3
    env["clock"][0] += srt.CARD_WAKE_SECS + 1
    _run(rt.tick_root(ROOT))
    card = [w for w in woke if "approval card" in w]
    assert card and "for Shell (" in card[0] and "cp shared/counts.md" in card[0]
    _run(rt.finish(ROOT, sb.STATE_EXPIRED, "the time limit was reached", who=sb.KIRO_CREW))
    env["clock"][0] += srt.FINAL_SETTLE_DELAY_SECS + 1
    _run(rt.tick_root(ROOT))
    end = [w for w in woke if w.startswith("the swarm run ended")]
    assert end and "for Shell (" in end[0] and "cp shared/counts.md" in end[0]
