"""Swarm mode routes: the start gate, role checks and the brief (rfc 5.1, 5.3, 5.3a)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew import swarm_board as sb
from kiro_crew import swarm_hold
from kiro_crew.dashboard import swarm_runtime as srt
from kiro_crew.dashboard.handlers import swarm as routes

ROOT = "dashboard_swarm_root"


class _Slot:
    def __init__(self, key: str, agent: str) -> None:
        self.key = key
        self.agent = agent
        self.agent_kind = "template"
        self.mode = ""
        self.backend = ""
        self.memory_mode = "persistent"
        self.running = False
        self._queue: list[Any] = []
        # What the person typed in the chat: the models and budgets these tests name
        # (owner ruling R1 admits only those).
        self.messages: list[dict[str, Any]] = [
            {
                "role": "user",
                "content": "Use model-a with model-b. Budget 50 credits, or 4 or 8.",
                "meta": {"human": True},
            }
        ]


class _State:
    def __init__(self) -> None:
        self.slots = {
            ROOT: _Slot(ROOT, "kirocrew-swarm"),
            "dashboard_plain": _Slot("dashboard_plain", "kirocrew"),
        }
        self.sessions = None

    def get_slot(self, key: str) -> Any:
        return self.slots.get(key)

    def push_slots_update(self) -> None:
        pass


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(sb, "swarms_root", lambda home=None: tmp_path / "swarms")
    swarm_hold.set_home(tmp_path)
    monkeypatch.setattr(routes.swarm_mode, "preview_on", lambda cfg=None: True)
    monkeypatch.setattr(routes.swarm_mode, "preview_state", lambda cfg=None: True)
    monkeypatch.setattr(srt, "audit", lambda *a, **k: None)
    # The deny-profile and daily-ceiling gates have their own tests.
    monkeypatch.setattr(routes, "deny_profile_refusal", lambda brief: "")
    monkeypatch.setattr(routes, "daily_spend", lambda *a, **k: 0.0)
    # The ceiling is off unless a test turns it on (its own tests are in test_swarm_v1_fixes).
    monkeypatch.setattr(routes, "daily_ceiling", lambda **k: 0.0)
    # This host's sandbox is the test's input (test_swarm_board_gate2 covers it).
    monkeypatch.setattr(routes, "member_sandbox_refusal", lambda: "")
    srt.reset_for_tests()
    state = _State()
    rt = srt.get(state)
    assert rt is not None
    monkeypatch.setattr(rt, "start", lambda: None)
    from kiro_crew.dashboard.handlers import crew_workers
    from kiro_crew.dashboard.handlers import work_ledger as ledger_routes

    async def no_gate(request: Any, op: str) -> None:
        return None

    monkeypatch.setattr(crew_workers, "_gate", no_gate)
    caller = {"key": ROOT}

    async def caller_key(request: Any, op: str) -> tuple[str, None]:
        return caller["key"], None

    monkeypatch.setattr(ledger_routes, "_caller_key", caller_key)
    application = web.Application()
    application["state"] = state
    yield {"app": application, "caller": caller, "rt": rt, "state": state}
    srt.reset_for_tests()
    swarm_hold.set_home(None)


def _req(
    app: Any, method: str, path: str, body: dict[str, Any] | None = None, slot: str = ROOT
) -> Any:
    payload = json.dumps(body or {}).encode()
    req = make_mocked_request(method, path, app=app, match_info={"slot": slot}, payload=None)

    async def _json() -> Any:
        return json.loads(payload)

    req.json = _json  # type: ignore[method-assign]
    # The kernel peer check attested the declared session (token_auth); the
    # unattested case has its own tests (test_swarm_board_gate2).
    req["peer_verified"] = True
    return req


def _call(handler: Any, req: Any) -> tuple[int, dict[str, Any]]:
    resp = asyncio.run(handler(req))
    return resp.status, json.loads(resp.body)


def test_swarm_start_tool_only_records_a_proposed_brief(app: dict[str, Any]) -> None:
    status, body = _call(
        routes.api_swarm_facilitator,
        _req(
            app["app"],
            "POST",
            "/api/swarm/facilitator",
            {
                "op": "start",
                "objective": "o",
                "done_when": "d",
                "style": "research",
                "style_reason": "checked",
            },
        ),
    )
    assert status == 200 and body["state"] == "proposed"
    ev = sb.read_events(ROOT)
    assert sb.run_state(ev) == "proposed" and sb.slots_of(ev) == {}
    assert sb.brief_of(ev)["style"] == "research"


def test_non_swarm_caller_gets_not_a_swarm(app: dict[str, Any]) -> None:
    app["caller"]["key"] = "dashboard_plain"
    status, body = _call(
        routes.api_swarm_facilitator,
        _req(app["app"], "POST", "/api/swarm/facilitator", {"op": "status"}),
    )
    assert status == 403 and body["code"] == "not_a_swarm"
    status, body = _call(
        routes.api_swarm_member, _req(app["app"], "POST", "/api/swarm/member", {"op": "read"})
    )
    assert status == 403 and body["code"] == "not_a_swarm"


def test_member_verbs_refuse_the_facilitator_and_facilitator_verbs_refuse_a_member(
    app: dict[str, Any],
) -> None:
    sb.record_brief(ROOT, sb.parse_brief({"objective": "o", "done_when": "d"}))
    sb.start(ROOT)
    sb.transition(ROOT, "m1", sb.SLOT_DISPATCHING, attempt="a")
    sb.transition(ROOT, "m1", sb.SLOT_DISPATCHED, session="dashboard_m1")
    app["state"].slots["dashboard_m1"] = _Slot("dashboard_m1", "kirocrew-swarm-member-read")
    status, body = _call(
        routes.api_swarm_member, _req(app["app"], "POST", "/api/swarm/member", {"op": "read"})
    )
    assert status == 403  # the facilitator is not a member
    app["caller"]["key"] = "dashboard_m1"
    for op in ("start", "stop"):
        status, body = _call(
            routes.api_swarm_facilitator,
            _req(app["app"], "POST", "/api/swarm/facilitator", {"op": op}),
        )
        assert status == 403 and body["code"] == "not_a_swarm"
    status, body = _call(
        routes.api_swarm_member, _req(app["app"], "POST", "/api/swarm/member", {"op": "read"})
    )
    assert status == 409 and body["code"] == "name_required"
    status, body = _call(
        routes.api_swarm_member,
        _req(app["app"], "POST", "/api/swarm/member", {"op": "read", "name": "ada"}),
    )
    assert status == 200 and body["you"] == "ada"


def test_start_is_refused_while_not_enabled(
    app: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    sb.record_brief(ROOT, sb.parse_brief({"objective": "o", "done_when": "d"}))
    monkeypatch.setattr(srt, "START_ENABLED", False)
    status, body = _call(routes.api_chat_swarm_start, _req(app["app"], "POST", "/start"))
    assert status == 409 and body["code"] == "start_not_enabled"
    assert sb.run_state(sb.read_events(ROOT)) == "proposed"


def test_start_with_session_control_off_creates_nothing(
    app: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard import session_control as sc

    sb.record_brief(ROOT, sb.parse_brief({"objective": "o", "done_when": "d"}))
    monkeypatch.setattr(srt, "START_ENABLED", True)

    async def _noop() -> None:
        return None

    monkeypatch.setattr(sc, "prewarm_enabled_check", _noop)
    monkeypatch.setattr(sc, "session_control_enabled", lambda: False)
    status, body = _call(routes.api_chat_swarm_start, _req(app["app"], "POST", "/start"))
    assert status == 409 and body["code"] == "session_control_disabled"
    assert sb.slots_of(sb.read_events(ROOT)) == {}


def test_start_applies_the_edited_style_and_plans_members(
    app: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard import session_control as sc

    sb.record_brief(ROOT, sb.parse_brief({"objective": "o", "done_when": "d"}))
    monkeypatch.setattr(srt, "START_ENABLED", True)

    async def _noop() -> None:
        return None

    async def _tick(root: str) -> None:
        return None

    monkeypatch.setattr(sc, "prewarm_enabled_check", _noop)
    monkeypatch.setattr(sc, "session_control_enabled", lambda: True)
    monkeypatch.setattr(srt, "backend_refusal", lambda state, slot: "")
    monkeypatch.setattr(app["rt"], "tick_root", _tick)
    status, body = _call(
        routes.api_chat_swarm_start,
        _req(app["app"], "POST", "/start", {"brief": {"style": "research", "members_at_start": 2}}),
    )
    assert status == 200, body
    ev = sb.read_events(ROOT)
    assert sb.run_state(ev) == "running" and sb.brief_of(ev)["style"] == "research"
    assert list(sb.slots_of(ev)) == ["m1", "m2"]


def test_routes_refused_with_the_preview_off(
    app: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(routes.swarm_mode, "preview_on", lambda cfg=None: False)
    status, body = _call(routes.api_chat_swarm, _req(app["app"], "GET", "/swarm"))
    assert status == 404 and body["code"] == "preview_off"
    status, body = _call(
        routes.api_swarm_facilitator,
        _req(app["app"], "POST", "/api/swarm/facilitator", {"op": "status"}),
    )
    assert status == 404


def test_research_add_member_is_refused_in_free_mode(app: dict[str, Any]) -> None:
    sb.record_brief(
        ROOT, sb.parse_brief({"objective": "o", "done_when": "d", "budget_credits": 50})
    )
    sb.start(ROOT)
    status, body = _call(
        routes.api_chat_swarm_recruit, _req(app["app"], "POST", "/recruit", {"recruit": 1})
    )
    assert status == 409 and body["code"] == "free_mode"


def test_start_refuses_a_budget_that_cannot_admit_one_member_turn(
    app: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard import session_control as sc

    sb.record_brief(ROOT, sb.parse_brief({"objective": "o", "done_when": "d", "budget_credits": 2}))
    monkeypatch.setattr(srt, "START_ENABLED", True)

    async def _noop() -> None:
        return None

    monkeypatch.setattr(sc, "prewarm_enabled_check", _noop)
    monkeypatch.setattr(sc, "session_control_enabled", lambda: True)
    monkeypatch.setattr(srt, "backend_refusal", lambda state, slot: "")
    monkeypatch.setattr(srt, "model_rate_prior", lambda model, now: 0.05)
    status, body = _call(routes.api_chat_swarm_start, _req(app["app"], "POST", "/start"))
    assert status == 409 and body["code"] == "budget_too_small"
    # R 1.3 for each of 3 members + one 60 s turn at 0.05/s (no orchestrator allowance)
    assert "6.9" in body["error"]
    assert sb.run_state(sb.read_events(ROOT)) == "proposed"


def test_resume_is_refused_when_not_paused(app: dict[str, Any]) -> None:
    sb.record_brief(ROOT, sb.parse_brief({"objective": "o", "done_when": "d"}))
    sb.start(ROOT)
    status, body = _call(routes.api_chat_swarm_resume, _req(app["app"], "POST", "/resume"))
    assert status == 409 and body["code"] == "not_paused"


def test_two_runs_at_once_and_each_route_targets_its_run(app: dict[str, Any]) -> None:
    sb.record_brief(ROOT, sb.parse_brief({"objective": "first", "done_when": "d"}))
    sb.start(ROOT)
    fac = {"op": "start", "objective": "second", "done_when": "d"}
    status, body = _call(routes.api_swarm_facilitator, _req(app["app"], "POST", "/f", fac))
    assert status == 200 and body["run"] == 2
    k2 = sb.board_key(ROOT, 2)
    sb.start(k2)
    status, view = _call(routes.api_chat_swarm, _req(app["app"], "GET", "/swarm?run=1"))
    assert status == 200 and view["run"] == 1 and view["brief"]["objective"] == "first"
    assert [(r["run"], r["state"]) for r in view["runs"]] == [(1, "running"), (2, "running")]
    status, view = _call(routes.api_chat_swarm, _req(app["app"], "GET", "/swarm"))
    assert view["run"] == 2 and view["brief"]["objective"] == "second"
    # The facilitator must name a run once two are live.
    status, body = _call(
        routes.api_swarm_facilitator, _req(app["app"], "POST", "/f", {"op": "stop"})
    )
    assert status == 409 and body["code"] == "run_required"
    status, body = _call(routes.api_chat_swarm_stop, _req(app["app"], "POST", "/stop", {"run": 2}))
    assert status == 200 and body["run"] == 2
    assert sb.run_states(ROOT) == {1: "running", 2: "stopped"}
    status, body = _call(routes.api_chat_swarm, _req(app["app"], "GET", "/swarm?run=9"))
    assert status == 404 and body["code"] == "unknown_run"


def test_the_chat_cap_refuses_a_new_run_with_its_reason(
    app: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(routes, "max_live_runs", lambda: 1)
    sb.record_brief(ROOT, sb.parse_brief({"objective": "first", "done_when": "d"}))
    fac = {"op": "start", "objective": "second", "done_when": "d", "run": "new"}
    status, body = _call(routes.api_swarm_facilitator, _req(app["app"], "POST", "/f", fac))
    assert status == 409 and body["code"] == "swarm_cap"
    assert "agent.swarm_max_live_runs" in body["error"]


def test_person_post_route_writes_and_is_refused_like_a_member_post(app: dict[str, Any]) -> None:
    sb.record_brief(ROOT, sb.parse_brief({"objective": "o", "done_when": "d"}))
    post = {"thread": "from-you", "text": "look at cost", "title": "From you"}
    status, body = _call(routes.api_chat_swarm_post, _req(app["app"], "POST", "/post", post))
    assert status == 400 and body["code"] == "not_started"
    sb.start(ROOT)
    status, body = _call(routes.api_chat_swarm_post, _req(app["app"], "POST", "/post", post))
    assert status == 200 and body["thread"] == "from-you"
    ev = [e for e in sb.read_events(ROOT) if e["kind"] == "post"]
    assert ev[-1]["who"] == sb.PERSON and ev[-1]["text"] == "look at cost"
    bad = {"thread": "Not An Id", "text": "x"}
    status, body = _call(routes.api_chat_swarm_post, _req(app["app"], "POST", "/post", bad))
    assert status == 400 and body["code"] == "invalid_value"


def test_person_note_route_reaches_every_member(app: dict[str, Any]) -> None:
    sb.record_brief(ROOT, sb.parse_brief({"objective": "o", "done_when": "d"}))
    sb.start(ROOT)
    status, body = _call(
        routes.api_chat_swarm_post, _req(app["app"], "POST", "/post", {"note": "web only"})
    )
    assert status == 200
    notes = [e for e in sb.read_events(ROOT) if e["kind"] == "note"]
    assert notes[-1]["who"] == sb.PERSON and notes[-1]["text"] == "web only"


def _open_start_gates(app: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> list[tuple]:
    from kiro_crew.dashboard import session_control as sc

    async def _noop() -> None:
        return None

    async def _tick(root: str) -> None:
        return None

    monkeypatch.setattr(srt, "START_ENABLED", True)
    monkeypatch.setattr(sc, "prewarm_enabled_check", _noop)
    monkeypatch.setattr(sc, "session_control_enabled", lambda: True)
    monkeypatch.setattr(srt, "backend_refusal", lambda state, slot: "")
    monkeypatch.setattr(app["rt"], "tick_root", _tick)
    monkeypatch.setattr(routes, "_run_files_root", lambda state, key: "/w/swarm-runs/x/run-1")
    audited: list[tuple] = []
    monkeypatch.setattr(routes, "audit", lambda *a, **k: audited.append(a))
    return audited


_BRIEF = {"op": "start", "objective": "o", "done_when": "d", "budget_credits": 50}


def test_swarm_start_only_proposes_in_the_normal_mode(
    app: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _open_start_gates(app, monkeypatch)
    app["state"].is_yolo_active = lambda: False
    status, body = _call(routes.api_swarm_facilitator, _req(app["app"], "POST", "/f", _BRIEF))
    assert status == 200 and body["state"] == "proposed" and "auto_started" not in body
    assert sb.run_state(sb.read_events(ROOT)) == "proposed"


def test_normal_mode_never_starts_a_run_without_the_start_press(
    app: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """e2e v1 (GPT F6): a second and third brief, a re-brief of the same run and the
    runtime's ticks leave a Normal-mode run proposed; only the panel's Start starts it."""
    _open_start_gates(app, monkeypatch)
    app["state"].is_yolo_active = lambda: False
    app["state"].slots[ROOT]._trust = False
    for body in (_BRIEF, {**_BRIEF, "run": 1}, {**_BRIEF, "run": "new", "name": "second"}):
        status, out = _call(routes.api_swarm_facilitator, _req(app["app"], "POST", "/f", body))
        assert status == 200 and out["state"] == "proposed" and "auto_started" not in out
    rt = app["rt"]
    for key in sb.board_keys(ROOT):
        asyncio.run(srt.SwarmRuntime.tick_root(rt, key))
        assert sb.run_state(sb.read_events(key)) == "proposed", key
    status, out = _call(routes.api_chat_swarm_start, _req(app["app"], "POST", "/start", {}))
    assert status == 200, out
    start = sb.start_event(sb.read_events(ROOT)) or {}
    assert not start.get("auto")  # the person's press, not a posture


@pytest.mark.parametrize("posture", ["yolo", "trust"])
def test_swarm_start_starts_at_once_under_yolo_or_trust_all(
    app: dict[str, Any], monkeypatch: pytest.MonkeyPatch, posture: str
) -> None:
    audited = _open_start_gates(app, monkeypatch)
    monkeypatch.setattr(routes, "daily_ceiling", lambda **k: 200000.0)
    app["state"].is_yolo_active = lambda: posture == "yolo"
    app["state"].yolo_reaches = lambda slot, **k: True
    if posture == "trust":
        app["state"].slots[ROOT]._trust = True
    # An unnamed brief is recorded but not started at once.
    status, body = _call(routes.api_swarm_facilitator, _req(app["app"], "POST", "/f", _BRIEF))
    assert status == 200 and body["state"] == "proposed" and "no name" in body["next"]
    named = {**_BRIEF, "name": f"auto-{posture}"}
    status, body = _call(routes.api_swarm_facilitator, _req(app["app"], "POST", "/f", named))
    assert status == 200, body
    assert body["auto_started"] == posture and body["state"] == "running"
    start = sb.start_event(sb.read_events(ROOT)) or {}
    assert start["auto"] == posture and start["who"] == sb.KIRO_CREW
    assert start["files"] == "/w/swarm-runs/x/run-1"
    assert any(a[1] == "auto_start" and a[2] == "ok" for a in audited)
    # The cap still holds: with the cap at one live run, the next brief is refused.
    monkeypatch.setattr(routes, "max_live_runs", lambda: 1)
    status, body = _call(
        routes.api_swarm_facilitator,
        _req(app["app"], "POST", "/f", {**named, "name": "other", "run": "new"}),
    )
    assert status == 409 and body["code"] == "swarm_cap"


def test_a_member_must_name_itself_before_anything_else(app: dict[str, Any]) -> None:
    sb.record_brief(ROOT, sb.parse_brief({"objective": "o", "done_when": "d"}))
    sb.start(ROOT)
    for sid, key in (("m1", "dashboard_m1"), ("m2", "dashboard_m2")):
        sb.transition(ROOT, sid, sb.SLOT_DISPATCHING, attempt="a")
        sb.transition(ROOT, sid, sb.SLOT_DISPATCHED, session=key)
        app["state"].slots[key] = _Slot(key, "kirocrew-swarm-member-read")
    app["caller"]["key"] = "dashboard_m1"
    post = {"op": "post", "kind": "post", "thread": "t", "text": "hi"}
    status, body = _call(routes.api_swarm_member, _req(app["app"], "POST", "/m", post))
    assert status == 409 and body["code"] == "name_required"
    read = {"op": "read", "name": "ada"}
    status, body = _call(routes.api_swarm_member, _req(app["app"], "POST", "/m", read))
    assert status == 200 and body["you"] == "ada"
    app["caller"]["key"] = "dashboard_m2"
    status, body = _call(routes.api_swarm_member, _req(app["app"], "POST", "/m", read))
    assert status == 409 and body["code"] == "name_taken"
    status, body = _call(
        routes.api_swarm_member, _req(app["app"], "POST", "/m", {"op": "read", "name": "grace"})
    )
    assert status == 200 and body["you"] == "grace"
    status, body = _call(routes.api_swarm_member, _req(app["app"], "POST", "/m", post))
    assert status == 200 and body["you"] == "grace"
    status, body = _call(
        routes.api_swarm_member, _req(app["app"], "POST", "/m", {"op": "read", "name": "lin"})
    )
    assert status == 409 and body["code"] == "name_set"


def test_a_brief_naming_a_model_the_login_lacks_is_refused(
    app: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard.handlers import core as core_routes

    seen: list[str] = []

    def check(name: str, request: Any, provider: Any = None, **kw: Any) -> str | None:
        seen.append(name)
        return "not offered to this login" if name == "model-x" else None

    monkeypatch.setattr(core_routes, "_validate_role_model", check)
    body = {"op": "start", "objective": "o", "done_when": "d"}
    status, out = _call(
        routes.api_swarm_facilitator,
        _req(app["app"], "POST", "/api/swarm/facilitator", {**body, "model": "model-x"}),
    )
    assert status == 400 and out["code"] == "model_unavailable"
    assert sb.brief_of(sb.read_events(ROOT)) is None
    status, out = _call(
        routes.api_swarm_facilitator,
        _req(
            app["app"],
            "POST",
            "/api/swarm/facilitator",
            {**body, "model": "model-a", "member_models": ["model-b"]},
        ),
    )
    assert status == 200
    assert sb.brief_of(sb.read_events(ROOT))["model"] == "model-a"
    assert seen == ["model-x", "model-a", "model-b"]


def test_swarm_status_reports_each_runs_name_and_a_reused_name_is_refused(
    app: dict[str, Any],
) -> None:
    body = {"op": "start", "objective": "o", "done_when": "d", "name": "loss"}
    status, _ = _call(
        routes.api_swarm_facilitator, _req(app["app"], "POST", "/api/swarm/facilitator", body)
    )
    assert status == 200
    status, out = _call(
        routes.api_swarm_facilitator,
        _req(app["app"], "POST", "/api/swarm/facilitator", {**body, "run": "new"}),
    )
    assert status == 409 and out["code"] == "run_name_taken"
    status, out = _call(
        routes.api_swarm_facilitator,
        _req(app["app"], "POST", "/api/swarm/facilitator", {"op": "status"}),
    )
    assert status == 200 and out["name"] == "loss"
    assert [r["name"] for r in out["runs"]] == ["loss"]


def test_a_member_cap_over_the_setting_is_refused_and_the_view_names_it(
    app: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import swarm_mode

    body = {"op": "start", "objective": "o", "done_when": "d", "member_cap": 40}
    monkeypatch.setattr(swarm_mode, "max_member_cap", lambda cfg=None: 12)
    status, out = _call(
        routes.api_swarm_facilitator, _req(app["app"], "POST", "/api/swarm/facilitator", body)
    )
    assert status == 400 and "agent.swarm_max_member_cap" in out["error"]
    monkeypatch.setattr(swarm_mode, "max_member_cap", lambda cfg=None: 60)
    status, out = _call(
        routes.api_swarm_facilitator, _req(app["app"], "POST", "/api/swarm/facilitator", body)
    )
    assert status == 200
    assert sb.brief_of(sb.read_events(ROOT))["member_cap"] == 40
    sb.start(ROOT, allowance=1.0)
    app["rt"].memory_holds[ROOT] = {"free_gb": 2.0, "floor_gb": 3.5}
    status, out = _call(
        routes.api_swarm_facilitator,
        _req(app["app"], "POST", "/api/swarm/facilitator", {"op": "status"}),
    )
    assert status == 200 and out["memory_hold"] == {"free_gb": 2.0, "floor_gb": 3.5}


def test_swarm_start_writes_its_decision_and_status_appends_one(
    app: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run_root = tmp_path / "ws" / "swarm-runs" / ROOT / "run-1"
    monkeypatch.setattr(routes, "_run_files_root", lambda state, key: str(run_root))
    status, body = _call(
        routes.api_swarm_facilitator,
        _req(
            app["app"],
            "POST",
            "/api/swarm/facilitator",
            {
                "op": "start",
                "objective": "o",
                "done_when": "d",
                "members_at_start": 2,
                "reason": "a second model for independent proof",
            },
        ),
    )
    assert status == 200, body
    _call(
        routes.api_swarm_facilitator,
        _req(app["app"], "POST", "/api/swarm/facilitator", {"op": "status", "decision": "stop"}),
    )
    text = (tmp_path / "ws" / "swarm-runs" / ROOT / "notes" / "decisions.md").read_text()
    assert "reason: a second model for independent proof" in text
    assert "2 members at start" in text
    assert "stop [chat total spend so far 0 credits: orchestrator 0, run members 0" in text


def test_swarm_start_refuses_a_budget_below_one_turn_and_names_the_minimum(
    app: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(srt, "model_rate_prior", lambda model, now: 0.05)
    status, body = _call(
        routes.api_swarm_facilitator,
        _req(
            app["app"],
            "POST",
            "/api/swarm/facilitator",
            {"op": "start", "objective": "o", "done_when": "d", "budget_credits": 4},
        ),
    )
    assert status == 409 and body["code"] == "budget_too_small"
    assert "at least 6.9 now" in body["error"]


def test_a_budget_raise_is_logged_to_decisions_with_old_and_new(
    app: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run_root = tmp_path / "ws" / "swarm-runs" / ROOT / "run-1"
    monkeypatch.setattr(routes, "_run_files_root", lambda state, key: str(run_root))
    sb.record_brief(ROOT, sb.parse_brief({"objective": "o", "done_when": "d", "budget_credits": 8}))
    sb.start(ROOT)
    status, body = _call(
        routes.api_chat_swarm_budget, _req(app["app"], "POST", "/budget", {"to": 13})
    )
    assert status == 200, body
    text = (tmp_path / "ws" / "swarm-runs" / ROOT / "notes" / "decisions.md").read_text()
    assert "run 1 budget raised from 8 to 13 by the person" in text
