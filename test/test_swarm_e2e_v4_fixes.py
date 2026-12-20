"""The fixes for the end-user (e2e) v4 parity reports.

Proposals follow their cited findings to newer versions; the orchestrator can load
goal-conductor; Kiro Crew writes the reconciled final goal total; a scoped poster and
mail reader; requests a person answers; the learned turn length; the servers label.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_swarm_e2e_v1_fixes import _members, _usage
from test_swarm_guardrails import ROOT, _events, _run, _settle_dispatch, _start
from test_swarm_guardrails import env  # noqa: F401
from test_swarm_routes import ROOT as PANEL_ROOT
from test_swarm_routes import _call, _req
from test_swarm_routes import app  # noqa: F401,F811

from kiro_crew import swarm_board as sb
from kiro_crew import swarm_files, swarm_mode
from kiro_crew.dashboard import swarm_runtime as srt

BOARD = "chat-4-swarm"
T0 = 1_800_000_000.0


def _running(home: Path, n: int = 3) -> None:
    sb.record_brief(
        BOARD,
        sb.parse_brief({"objective": "o", "done_when": "d", "members_at_start": n}),
        home=home,
        now=T0,
    )
    sb.start(BOARD, home=home, now=T0 + 10)
    for i in range(1, n + 1):
        sid = f"m{i}"
        sb.transition(BOARD, sid, sb.SLOT_DISPATCHING, home=home, attempt=f"a{i}", now=T0 + 11)
        sb.transition(BOARD, sid, sb.SLOT_DISPATCHED, home=home, session=f"s{i}", now=T0 + 11)
        sb.transition(BOARD, sid, sb.SLOT_SEEDED, home=home, now=T0 + 12)
        sb.join(BOARD, f"s{i}", home=home, now=T0 + 13)


def _post(home: Path, who: str, kind: str, body: dict[str, Any], at: float) -> dict[str, Any]:
    ev, _ = sb.post(BOARD, who, kind, body, home=home, now=at)
    return ev


def _opus_sequence(home: Path) -> str:
    """Opus N13: p1 cites tier-md v1, then the members publish v2..v6."""
    _running(home)
    _post(home, "m2", "finding", {"finding": "tier-md", "text": "v1"}, T0 + 20)
    pid = str(
        _post(home, "m2", "propose", {"text": "tier", "cites": {"tier-md": 1}}, T0 + 21)["proposal"]
    )
    for i, who in enumerate(("m1", "m3", "m1", "m3", "m2"), start=2):
        _post(home, who, "finding", {"finding": "tier-md", "text": f"v{i}"}, T0 + 21 + i)
    return pid


# ── ruling 1: a proposal follows its findings ────────────────────────────


def test_the_opus_sequence_ends_accepted_on_the_latest_version(tmp_path: Path) -> None:
    pid = _opus_sequence(tmp_path)
    _post(tmp_path, "m1", "endorse", {"proposal": pid}, T0 + 40)
    _post(tmp_path, "m3", "endorse", {"proposal": pid}, T0 + 41)
    row = sb.evaluate_proposals(sb.read_events(BOARD, tmp_path), T0 + 42)[pid]
    assert row["follows"] == {"tier-md": 6}
    assert row["status"] == "accepted"
    assert sb.passing_proposal(sb.read_events(BOARD, tmp_path), T0 + 42) == pid
    view = sb.board_view(sb.read_events(BOARD, tmp_path), T0 + 42)
    assert next(p for p in view["proposals"] if p["proposal"] == pid)["follows"] == {"tier-md": 6}


def test_a_challenge_on_the_latest_version_blocks_it(tmp_path: Path) -> None:
    pid = _opus_sequence(tmp_path)
    _post(tmp_path, "m1", "endorse", {"proposal": pid}, T0 + 40)
    _post(tmp_path, "m3", "challenge", {"proposal": pid, "text": "v6 drops item 4"}, T0 + 41)
    row = sb.evaluate_proposals(sb.read_events(BOARD, tmp_path), T0 + 42)[pid]
    assert row["status"] == "challenged"
    _post(tmp_path, "m3", "withdraw", {"proposal": pid}, T0 + 43)
    _post(tmp_path, "m3", "endorse", {"proposal": pid}, T0 + 44)
    assert sb.passing_proposal(sb.read_events(BOARD, tmp_path), T0 + 45) == pid


def test_an_endorsement_counts_unless_a_later_version_is_challenged(tmp_path: Path) -> None:
    _running(tmp_path)
    _post(tmp_path, "m2", "finding", {"finding": "f", "text": "v1"}, T0 + 20)
    pid = str(
        _post(tmp_path, "m2", "propose", {"text": "t", "cites": {"f": 1}}, T0 + 21)["proposal"]
    )
    _post(tmp_path, "m1", "endorse", {"proposal": pid}, T0 + 22)  # on v1
    _post(tmp_path, "m3", "finding", {"finding": "f", "text": "v2"}, T0 + 23)
    _post(tmp_path, "m3", "challenge", {"proposal": pid, "text": "v2 is wrong"}, T0 + 24)
    _post(tmp_path, "m2", "finding", {"finding": "f", "text": "v3"}, T0 + 25)
    row = sb.evaluate_proposals(sb.read_events(BOARD, tmp_path), T0 + 26)[pid]
    # The v2 challenge has lapsed (v3 is the latest), but m1 endorsed v1 before it.
    assert row["open_challenges"] == [] and row["lapsed_challenges"][0]["by"] == "m3"
    assert row["counted_endorsers"] == [] and row["status"] == "open"
    _post(tmp_path, "m1", "endorse", {"proposal": pid}, T0 + 27)  # again, on v3
    assert sb.passing_proposal(sb.read_events(BOARD, tmp_path), T0 + 28) == ""  # 1 of 2
    _post(tmp_path, "m3", "withdraw", {"proposal": pid}, T0 + 29)
    _post(tmp_path, "m3", "endorse", {"proposal": pid}, T0 + 30)
    assert sb.passing_proposal(sb.read_events(BOARD, tmp_path), T0 + 31) == pid


def test_a_proposer_can_withdraw_its_proposal(tmp_path: Path) -> None:
    pid = _opus_sequence(tmp_path)
    _post(tmp_path, "m2", "withdraw", {"proposal": pid}, T0 + 40)
    _post(tmp_path, "m1", "endorse", {"proposal": pid}, T0 + 41)
    _post(tmp_path, "m3", "endorse", {"proposal": pid}, T0 + 42)
    assert (
        sb.evaluate_proposals(sb.read_events(BOARD, tmp_path), T0 + 43)[pid]["status"]
        == "withdrawn"
    )
    with pytest.raises(sb.SwarmError) as exc:
        _post(tmp_path, "m1", "withdraw", {"proposal": pid}, T0 + 44)
    assert exc.value.code == "no_challenge"


# ── ruling 2: the orchestrator can load goal-conductor ───────────────────


def test_the_orchestrator_maps_goal_conductor_and_dispatches_on_a_plain_ask() -> None:
    from kiro_crew.agent_materialization import skill_resources, swarm_agents

    cfg = swarm_agents.facilitator_config()
    for uri in skill_resources.prompt_skill_uris("swarm-facilitator", "goal-conductor"):
        assert uri in cfg["resources"]
    prompt = cfg["prompt"]
    # A plain ask, with no tool name in it, is a dispatch.
    assert "asks for a worker, a file written or a report posted is asking you to call" in prompt
    assert "work_dispatch: never stop because a skill did not load" in prompt
    assert "@kirocrew-dashboard/work_dispatch" in cfg["allowedTools"]


# ── ruling 3: Kiro Crew writes the reconciled final goal total ───────────


def test_the_final_goal_total_line_equals_the_route_after_the_settle(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path  # noqa: F811
) -> None:
    from kiro_crew.dashboard.handlers import swarm as routes

    rows = _usage(monkeypatch)
    run_root = tmp_path / "ws" / "swarm-runs" / ROOT / "run-1"
    monkeypatch.setattr(routes, "_run_files_root", lambda state, key: str(run_root))
    monkeypatch.setattr(routes, "_workers", lambda root: [])
    fac = {"total": 8.1024}
    monkeypatch.setattr(routes, "_usage_total", lambda root: fac["total"])
    _start(env, members_at_start=2, budget_credits=40)
    rt = env["rt"]
    _run(_settle_dispatch(rt))
    k1, _ = _members(env)
    rows[k1] = [(env["clock"][0] + 1, 14.195, 60.0)]
    _run(rt.finish(ROOT, sb.STATE_STOPPED, "person", who=sb.PERSON))
    env["clock"][0] += srt.FINAL_SETTLE_DELAY_SECS + 1
    _run(rt.tick_root(ROOT))
    assert ROOT in rt._goal_watch
    env["state"].slots[ROOT].running = True  # the orchestrator's closeout turn
    _run(rt._goal_close_tick())
    fac["total"] = 10.9813  # its usage row lands when the turn ends
    env["state"].slots[ROOT].running = False
    _run(rt._goal_close_tick())
    env["clock"][0] += srt.GOAL_CLOSE_SETTLE_SECS + 1
    _run(rt._goal_close_tick())
    text = (run_root.parent / "notes" / "decisions.md").read_text()
    finals = [ln for ln in text.splitlines() if "final goal total" in ln]
    assert len(finals) == 1
    route = routes._view(rt, ROOT, _events())["chat_spend"]
    assert route["total"] == pytest.approx(25.1763)
    assert "final goal total 25.1763 credits" in finals[0]
    assert "orchestrator 10.9813, run members 14.195, workers 0" in finals[0]
    # Nothing new happened: the same total is not written twice.
    _run(routes.note_final_goal_total(env["state"], rt, ROOT))
    assert text == (run_root.parent / "notes" / "decisions.md").read_text()


# ── ruling 4: a scoped poster, a mail reader, and no posting otherwise ───


def _notes(tmp_path: Path) -> Path:
    run_root = tmp_path / "ws" / "swarm-runs" / PANEL_ROOT / "run-1"
    swarm_files.ensure_notes(run_root)
    return run_root


def _poster(
    app: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path  # noqa: F811
) -> Any:
    from kiro_crew.dashboard.handlers import swarm as routes

    run_root = _notes(tmp_path)
    monkeypatch.setattr(routes, "_run_files_root", lambda state, key: str(run_root))
    poster = SimpleNamespace(
        key="dashboard_poster", agent=swarm_mode.SWARM_POSTER_AGENT, _created_by=PANEL_ROOT
    )
    app["state"].slots[poster.key] = poster
    app["caller"]["key"] = poster.key
    monkeypatch.setattr(
        routes.swarm_mode,
        "slot_is_swarm_root",
        lambda slot: slot is app["state"].slots.get(PANEL_ROOT),
    )
    srt.POST_INTENTS.clear()
    return run_root


def _publish(app: dict[str, Any], **body: Any) -> tuple[int, dict[str, Any]]:  # noqa: F811
    from kiro_crew.dashboard.handlers import swarm as routes

    return _call(
        routes.api_swarm_member,
        _req(app["app"], "POST", "/api/swarm/member", {"op": "publish", **body}),
    )


def test_a_poster_posts_only_to_a_listed_destination_once_per_key(
    app: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path  # noqa: F811
) -> None:
    run_root = _poster(app, monkeypatch, tmp_path)
    monkeypatch.setattr(swarm_mode, "poster_dry_run", lambda cfg=None: True)
    status, body = _publish(app, destination="slack:C0C19HBDUA3", key="daily-2026-12-20", text="hi")
    assert status == 403 and body["code"] == "destination_not_listed"
    dest = swarm_files.notes_dir(run_root) / "destinations.md"
    dest.write_text(dest.read_text() + "- slack:C0C19HBDUA3\n")
    status, body = _publish(app, destination="slack:C0C19HBDUA3", key="daily-2026-12-20", text="hi")
    assert status == 200 and body["dry_run"] is True
    posts = (swarm_files.notes_dir(run_root) / "posts.md").read_text()
    assert "dry-run key=`daily-2026-12-20` to slack:C0C19HBDUA3: hi" in posts
    status, body = _publish(
        app, destination="slack:C0C19HBDUA3", key="daily-2026-12-20", text="again"
    )
    assert status == 409 and body["code"] == "duplicate_key"
    # In dry run the Slack tool itself is refused too.
    poster = app["state"].slots["dashboard_poster"]
    why = srt.post_gate_refusal(
        poster,
        "ai-community-slack-mcp",
        "post_message",
        {"channel": "C0C19HBDUA3", "text": "hi"},
        [],
    )
    assert why.startswith("dry run")


def test_a_live_poster_sends_exactly_the_approved_post(
    app: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path  # noqa: F811
) -> None:
    run_root = _poster(app, monkeypatch, tmp_path)
    monkeypatch.setattr(swarm_mode, "poster_dry_run", lambda cfg=None: False)
    dest = swarm_files.notes_dir(run_root) / "destinations.md"
    dest.write_text(dest.read_text() + "- slack:C1\n")
    poster = app["state"].slots["dashboard_poster"]
    slack = "ai-community-slack-mcp"
    assert srt.post_gate_refusal(poster, slack, "post_message", {"channel": "C1", "text": "x"}, [])
    status, _ = _publish(app, destination="slack:C1", key="k1", text="report")
    assert status == 200
    assert srt.post_gate_refusal(
        poster, slack, "post_message", {"channel": "C2", "text": "report"}, []
    )
    assert srt.post_gate_refusal(
        poster, slack, "post_message", {"channel": "C1", "text": "other"}, []
    )
    assert (
        srt.post_gate_refusal(
            poster, slack, "post_message", {"channel": "C1", "text": "report"}, []
        )
        == ""
    )
    assert (
        "sent key=`k1` to slack:C1: report"
        in (swarm_files.notes_dir(run_root) / "posts.md").read_text()
    )
    # Consumed: the same call again is refused, and so is the key.
    assert srt.post_gate_refusal(
        poster, slack, "post_message", {"channel": "C1", "text": "report"}, []
    )
    status, body = _publish(app, destination="slack:C1", key="k1", text="report")
    assert status == 409 and body["code"] == "duplicate_key"


def test_members_and_workers_never_post_and_nobody_but_the_person_writes_destinations() -> None:
    slack = "ai-community-slack-mcp"
    args = {"channel": "C1", "text": "x"}
    member = SimpleNamespace(key="m", agent=swarm_mode.SWARM_MEMBER_OPEN_AGENT)
    worker = SimpleNamespace(key="w", agent=swarm_mode.SWARM_WORKER_AGENT)
    reader = SimpleNamespace(key="r", agent=swarm_mode.SWARM_MAIL_READER_AGENT)
    for slot in (member, worker, reader):
        assert "do not post" in srt.post_gate_refusal(slot, slack, "post_message", args, [])
    orchestrator = SimpleNamespace(key="o", agent=swarm_mode.SWARM_AGENT)
    path = "/ws/swarm-runs/chat-1/notes/destinations.md"
    for slot in (member, worker, orchestrator):
        assert "person's own" in srt.post_gate_refusal(slot, "", "fs_write", {}, [path])
    # Any other session is untouched.
    plain = SimpleNamespace(key="p", agent="kirocrew")
    assert srt.post_gate_refusal(plain, slack, "post_message", args, [path]) == ""
    assert srt.post_gate_refusal(member, "", "fs_write", {}, ["/ws/run-1/members/m1/a.md"]) == ""


def test_scoped_workers_open_only_from_a_swarm_chat_with_only_their_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.agent_materialization import swarm_agents

    assert swarm_mode.scoped_worker_refusal(None, "dashboard_plain", swarm_mode.SWARM_POSTER_AGENT)
    assert swarm_mode.scoped_worker_refusal(None, "dashboard_plain", "kirocrew-worker") == ""
    monkeypatch.setattr(
        swarm_agents,
        "_person_servers",
        lambda: {
            "ai-community-slack-mcp": {"command": "s"},
            "aws-outlook-mcp": {"command": "o"},
            "builder-mcp": {"command": "b"},
        },
    )
    stock = {"prompt": "p", "mcpServers": {"kirocrew-work": {"command": "w"}}}
    poster = swarm_agents.poster_config(stock)
    assert set(poster["mcpServers"]) == {
        "kirocrew-work",
        "ai-community-slack-mcp",
        "kirocrew-swarm-board",
    }
    assert "@ai-community-slack-mcp/post_message" in poster["tools"]
    assert "@ai-community-slack-mcp/post_message" not in poster["allowedTools"]
    assert "@kirocrew-swarm-board/swarm_publish" in poster["allowedTools"]
    assert not any(t in poster["tools"] for t in ("fs_write", "execute_bash"))
    reader = swarm_agents.mail_reader_config(stock)
    assert set(reader["mcpServers"]) == {"kirocrew-work", "aws-outlook-mcp"}
    outlook = [t for t in reader["tools"] if t.startswith("@aws-outlook-mcp/")]
    assert sorted(outlook) == sorted(f"@aws-outlook-mcp/{t}" for t in swarm_mode.MAIL_READ_TOOLS)


# ── ruling 5: requests a person answers ──────────────────────────────────


def test_a_request_is_listed_until_the_person_answers_it_and_that_wakes_the_orchestrator(
    app: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path  # noqa: F811
) -> None:
    from kiro_crew.dashboard.handlers import swarm as routes

    run_root = _notes(tmp_path)
    monkeypatch.setattr(routes, "_run_files_root", lambda state, key: str(run_root))
    sb.record_brief(PANEL_ROOT, sb.parse_brief({"objective": "o", "done_when": "d"}))
    status, body = _call(
        routes.api_swarm_facilitator,
        _req(
            app["app"],
            "POST",
            "/f",
            {
                "op": "request",
                "action": "open",
                "what": "grade 40 rows",
                "owner": "the person",
                "due": "2026-12-21",
                "unblocks": "the graded file path",
            },
        ),
    )
    assert status == 200 and body["request"]["id"] == "R-001"
    view = routes._view(app["rt"], PANEL_ROOT, sb.read_events(PANEL_ROOT))
    assert [r["id"] for r in view["requests"]] == ["R-001"]
    woke: list[str] = []

    async def wake(root: str, reason: str, *, urgent: bool = False) -> None:
        woke.append(reason)

    monkeypatch.setattr(app["rt"], "wake_facilitator", wake)
    status, body = _call(
        routes.api_chat_swarm_answer,
        _req(app["app"], "POST", "/answer", {"id": "R-001", "answer": "graded: /tmp/labels.csv"}),
    )
    assert status == 200 and body["request"]["state"] == "answered"
    assert woke and "R-001" in woke[0] and "graded: /tmp/labels.csv" in woke[0]
    assert routes._view(app["rt"], PANEL_ROOT, sb.read_events(PANEL_ROOT))["requests"] == []
    text = (swarm_files.notes_dir(run_root) / "requests.md").read_text()
    assert "R-001 open: grade 40 rows" in text and "R-001 answered by the person" in text
    status, body = _call(
        routes.api_chat_swarm_answer,
        _req(app["app"], "POST", "/answer", {"id": "R-001", "answer": "x"}),
    )
    assert status == 409 and body["code"] == "not_open"


# ── ruling 6: the finish figure uses the learned turn length ─────────────


def test_the_turn_length_is_learned_per_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(srt, "_MODEL_TURNS", {})
    assert srt.model_turn_secs("claude-opus-5.5") == srt.START_TURN_SECS
    for i, secs in enumerate((82.0, 89.0)):
        srt.record_member_turn("claude-opus-5.5", f"m{i}", f"t{i}", float(i), 5.5, secs)
    assert srt.model_turn_secs("claude-opus-5.5") == pytest.approx((82 + 2 * 89) / 3)


# ── ruling 7: an empty server list says all configured servers ───────────


def test_an_empty_server_list_is_labelled_all_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.agent_materialization import swarm_agents
    from kiro_crew.dashboard.handlers import swarm as routes

    monkeypatch.setattr(swarm_agents, "person_server_names", lambda: ["a", "b", "c"])
    spec, bad = routes._member_spec_for(
        sb.parse_brief({"objective": "o", "done_when": "d", "tools": "open"})
    )
    assert not bad and spec["servers_scope"] == "all configured servers (3)"
    spec, _ = routes._member_spec_for(sb.parse_brief({"objective": "o", "done_when": "d"}))
    assert spec["servers_scope"] == "none (read-only run)"


def test_the_posts_log_template_and_destinations_template_exist(tmp_path: Path) -> None:
    folder = swarm_files.ensure_notes(tmp_path / "swarm-runs" / "c" / "run-1")
    assert (folder / "destinations.md").exists() and (folder / "posts.md").exists()
    assert swarm_files.read_destinations(tmp_path / "swarm-runs" / "c" / "run-1") == set()
    assert (
        json.dumps(sorted(swarm_files.posted_keys(tmp_path / "swarm-runs" / "c" / "run-1"))) == "[]"
    )


# ── smoke on b055d84: the total at goal close, and reading destinations.md ─


def test_the_final_total_is_rewritten_when_the_goal_closes_after_more_work(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path  # noqa: F811
) -> None:
    # Smoke: one line at 8.6304 after the run ended; the goal went on (workers,
    # requests) and closed at 23.3562, but no second line was written.
    from kiro_crew.dashboard.handlers import swarm as routes

    rows = _usage(monkeypatch)
    run_root = tmp_path / "ws" / "swarm-runs" / ROOT / "run-1"
    monkeypatch.setattr(routes, "_run_files_root", lambda state, key: str(run_root))
    spend = {"fac": 2.213, "workers": 0.0}
    monkeypatch.setattr(routes, "_usage_total", lambda root: spend["fac"])
    monkeypatch.setattr(
        routes, "_workers", lambda root: [{"spend": spend["workers"]}] if spend["workers"] else []
    )
    _start(env, members_at_start=2, budget_credits=40)
    rt = env["rt"]
    _run(_settle_dispatch(rt))
    k1, _ = _members(env)
    rows[k1] = [(env["clock"][0] + 1, 6.4174, 60.0)]
    _run(rt.finish(ROOT, sb.STATE_STOPPED, "person", who=sb.PERSON))
    env["clock"][0] += srt.FINAL_SETTLE_DELAY_SECS + 1
    _run(rt.tick_root(ROOT))
    _run(rt._goal_close_tick())
    env["clock"][0] += srt.GOAL_CLOSE_SETTLE_SECS + 1
    _run(rt._goal_close_tick())
    decisions = run_root.parent / "notes" / "decisions.md"
    assert "final goal total 8.6304 credits" in decisions.read_text()
    # The goal goes on: workers report and the orchestrator works, then closes it.
    env["state"].slots[ROOT].running = True
    _run(rt._goal_close_tick())
    spend.update(fac=13.5909, workers=3.3479)
    env["state"].slots[ROOT].running = False
    _run(rt._goal_close_tick())
    env["clock"][0] += srt.GOAL_CLOSE_SETTLE_SECS + 1
    _run(rt._goal_close_tick())
    finals = [ln for ln in decisions.read_text().splitlines() if "final goal total" in ln]
    route = routes._view(rt, ROOT, _events())["chat_spend"]
    assert route["total"] == pytest.approx(23.3562)
    assert len(finals) == 1 and "final goal total 23.3562 credits" in finals[0]
    # Idempotent: more idle ticks write nothing new.
    before = decisions.read_text()
    env["clock"][0] += srt.GOAL_CLOSE_SETTLE_SECS + 1
    _run(rt._goal_close_tick())
    assert decisions.read_text() == before


def test_a_swarm_session_reads_destinations_but_never_writes_it() -> None:
    path = "/ws/swarm-runs/chat-1/notes/destinations.md"
    orchestrator = SimpleNamespace(key="o", agent=swarm_mode.SWARM_AGENT)
    member = SimpleNamespace(key="m", agent=swarm_mode.SWARM_MEMBER_OPEN_AGENT)
    for slot in (orchestrator, member):
        assert srt.post_gate_refusal(slot, "", "fs_read", {}, [path]) == ""
        assert srt.post_gate_refusal(slot, "", "grep", {}, [path]) == ""
        for writer in ("fs_write", "str_replace", "execute_bash"):
            assert "person's own" in srt.post_gate_refusal(slot, "", writer, {}, [path])
