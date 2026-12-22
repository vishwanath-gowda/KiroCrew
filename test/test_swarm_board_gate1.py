"""Swarm board gate 1: wake cap, model and budget source (R1), board log copy,
state.json, wake ids, swarm_status fit (handoff D1, D2, D5-D7, Q4, Q5, PB1).

The run-4 replay uses ``fixtures/swarm_board/run4_shape.jsonl.gz``: run 4's 679
events with every member text replaced by ``x`` of the same length (mentions kept,
ids renamed), so wake targets and byte sizes match the real run.
"""

from __future__ import annotations

import gzip
import json
import os
import statistics
from pathlib import Path
from typing import Any

import pytest
from test_swarm_guardrails import env  # noqa: F401
from test_swarm_guardrails import ROOT, _events, _join_all, _run, _settle_dispatch, _start
from test_swarm_routes import ROOT as ROUTES_ROOT
from test_swarm_routes import app  # noqa: F401
from test_swarm_routes import _call, _req

from kiro_crew import swarm_board as sb
from kiro_crew import swarm_board_log as board_log
from kiro_crew import swarm_board_views as sbv
from kiro_crew import swarm_sizing
from kiro_crew.dashboard import swarm_runtime as srt
from kiro_crew.dashboard.handlers import swarm as routes

FIXTURE = Path(__file__).parent / "fixtures" / "swarm_board" / "run4_shape.jsonl.gz"


def _run4() -> list[dict[str, Any]]:
    return [json.loads(line) for line in gzip.decompress(FIXTURE.read_bytes()).splitlines()]


# ── Q4: no wake reason is dropped by the hourly cap ───────────────────────


def _joined_key(env: dict[str, Any]) -> str:  # noqa: F811
    _start(env, members_at_start=2)
    rt = env["rt"]
    _run(_settle_dispatch(rt))
    _run(_join_all(rt))
    rt.delivered.clear()
    return str(sb.slots_of(_events())["m1"]["session"])


def test_past_the_cap_a_reason_waits_and_is_delivered_later(
    env: dict[str, Any],  # noqa: F811
) -> None:
    rt = env["rt"]
    key = _joined_key(env)
    now = env["clock"][0]
    rt._wake_capped[key] = [now - 3000 + i for i in range(srt.WAKE_MAX_PER_HOUR)]
    rt._wake_sent[key] = list(rt._wake_capped[key])
    rt._queue_wake(key, "new post by m2 in thread a (#7)", False)
    _run(rt._flush_wakes(ROOT))
    assert not [t for k, t in rt.delivered if k == key]
    assert rt.wakes_deferred[ROOT] == 1 and rt._wake_pending[key]
    _run(rt._flush_wakes(ROOT))  # counted once, not on every tick
    assert rt.wakes_deferred[ROOT] == 1
    env["clock"][0] = now + 601  # the oldest capped wake leaves the hour
    _run(rt._flush_wakes(ROOT))
    texts = [t for k, t in rt.delivered if k == key]
    assert len(texts) == 1 and "thread a (#7)" in texts[0]


def test_an_exempt_wake_carries_held_reasons_and_does_not_use_the_cap(
    env: dict[str, Any],  # noqa: F811
) -> None:
    rt = env["rt"]
    key = _joined_key(env)
    for i in range(srt.WAKE_MAX_PER_HOUR + 3):
        rt._queue_wake(key, f"the gateway restarted (#{i})", True)
        _run(rt._flush_wakes(ROOT))
        env["clock"][0] += 61
    assert rt._wake_capped.get(key, []) == []  # exempt wakes are not what the cap counts
    rt._queue_wake(key, "new post by m2 in thread b (#90)", False)
    _run(rt._flush_wakes(ROOT))
    assert "thread b (#90)" in rt.delivered[-1][1]


def test_a_proposal_wakes_every_voter_past_the_cap(tmp_path: Path) -> None:
    events = _run4()
    p2 = next(e for e in events if e.get("kind") == "propose" and e.get("proposal") == "p2")
    before = [e for e in events if e["seq"] < p2["seq"]]
    targets = sb.wake_targets([*before, p2], p2)
    assert len(targets) == 24 and all(exempt for _, exempt in targets.values())
    assert all(why.endswith(f"(#{p2['seq']})") for why, _ in targets.values())


def _replay(rt: srt.SwarmRuntime, events: list[dict[str, Any]], clock: list[float]) -> None:
    """Feed run 4's events through ``wake_targets`` and the real ``_flush_wakes``, one
    simulated second at a time; ``rt.delivered`` collects the wakes."""
    slots = sb.slots_of(events)
    for row in slots.values():
        if row["session"]:
            rt.index[row["session"]] = ROOT

    async def no_publish(root: str) -> None:
        return None

    rt._publish_board = no_publish  # type: ignore[method-assign]

    async def go() -> None:
        i = 0
        clock[0] = float(events[0]["at"])
        end = float(events[-1]["at"]) + 120
        while clock[0] <= end:
            while i < len(events) and float(events[i]["at"]) <= clock[0]:
                ev = events[i]
                for sid, (why, exempt) in sb.wake_targets(events[: i + 1], ev).items():
                    key = slots.get(sid, {}).get("session")
                    if key:
                        rt._queue_wake(key, why, exempt)
                i += 1
            await rt._flush_wakes(ROOT)
            clock[0] += 1.0

    _run(go())


def test_run4_replay_wakes_every_live_member_after_the_reproposal(
    env: dict[str, Any],  # noqa: F811
) -> None:
    rt = env["rt"]
    events = _run4()
    _replay(rt, events, env["clock"])
    p2 = next(e for e in events if e.get("kind") == "propose" and e.get("proposal") == "p2")
    slots = sb.slots_of(events)
    voters = [s for s in p2["voters"] if slots[s]["session"]]
    woken = {
        k
        for k, text in rt.delivered
        if f"(#{p2['seq']})" in text and not text.startswith("[Swarm update] the board changed")
    }
    assert {slots[s]["session"] for s in voters} <= woken
    # Nothing was deleted: every reason still waiting is waiting, not gone.
    assert all(isinstance(p, tuple) for v in rt._wake_pending.values() for p in v)


def test_run4_replay_wake_read_p90_is_under_10_kb(env: dict[str, Any]) -> None:  # noqa: F811
    """The owner's traffic bar: a member's read on a wake (``swarm_read``) at p90."""
    rt = env["rt"]
    events = _run4()
    _replay(rt, events, env["clock"])
    by_key = {r["session"]: sid for sid, r in sb.slots_of(events).items() if r["session"]}
    marks: dict[str, int] = {}
    sizes: list[int] = []
    at_of = {e["seq"]: float(e["at"]) for e in events}
    deliveries: list[tuple[float, str]] = []
    # Recover each delivery's time from the newest seq its text names.
    for key, text in rt.delivered:
        seqs = [int(x) for x in __import__("re").findall(r"#(\d+)\)", text)]
        if seqs and key in by_key:
            deliveries.append((at_of[max(seqs)], key))
    for at, key in sorted(deliveries):
        sid = by_key[key]
        prefix = [e for e in events if float(e["at"]) <= at]
        view = sbv.member_view(prefix, sid, marks.get(sid, 0), at)
        sizes.append(board_log.size_of(view))
        marks[sid] = prefix[-1]["seq"]
    assert len(sizes) > 200
    p90 = statistics.quantiles(sizes, n=10)[-1]
    print(
        f"run4 replay: {len(sizes)} wake reads, median {statistics.median(sizes):.0f}, p90 {p90:.0f}, max {max(sizes)}"
    )
    assert p90 < 10_000, f"p90 {p90:.0f} chars over {len(sizes)} wake reads"


# ── D5: a wake names ids and seqs only, and the exact text passes ─────────


def test_every_wake_reason_survives_the_formatter_exactly() -> None:
    events = _run4()
    names = sb.names_of(events)
    reasons: set[str] = set()
    for i, ev in enumerate(events):
        for why, _ in sb.wake_targets(events[: i + 1], ev).values():
            reasons.add(why)
    assert reasons
    for why in reasons:
        text = srt.wake_text([why], "/runs/chat-shape/run-4/board/events.jsonl")
        assert why in text, why
        assert "the board changed" not in text
    assert names  # mentions of chosen names were kept in the fixture


def test_a_check_failure_wake_names_its_seq(env: dict[str, Any]) -> None:  # noqa: F811
    text = srt.wake_text(["the check of proposal p1 ended: fail (#523)"], "/r/board/events.jsonl")
    assert text.startswith("[Swarm update] the check of proposal p1 ended: fail (#523).")
    assert "/r/board/events.jsonl" in text


# ── D1, D2, D6, D7: the board log copy and state.json ─────────────────────


def _board(env: dict[str, Any], files: Path) -> Path:  # noqa: F811
    b = sb.parse_brief({"objective": "o", "done_when": "d", "members_at_start": 2})
    sb.record_brief(ROOT, b)
    sb.start(ROOT, allowance=0.0, now=env["clock"][0], files=str(files))
    env["rt"].track(ROOT)
    return files / "board"


def test_the_copy_is_every_event_byte_for_byte_and_read_only(
    env: dict[str, Any],  # noqa: F811
) -> None:
    folder = _board(env, env["home"] / "run-1")
    sb.system(ROOT, "spend", settled=1.5, in_flight=0.0, by={"m1": 1.5})
    log = folder / board_log.LOG_FILE_NAME
    assert log.read_bytes() == sb.events_path(ROOT).read_bytes()
    lines = log.read_bytes().splitlines()
    assert [json.loads(x)["seq"] for x in lines] == list(range(1, len(lines) + 1))
    assert any(json.loads(x)["kind"] == "spend" for x in lines)
    if os.name != "nt":
        assert board_log.is_read_only(log) and board_log.is_read_only(folder / "state.json")
        assert not os.access(folder, os.W_OK)


def test_a_write_is_in_the_copy_before_its_wake_is_queued(
    env: dict[str, Any],  # noqa: F811
) -> None:
    folder = _board(env, env["home"] / "run-1")
    rt = env["rt"]
    _run(_settle_dispatch(rt))
    _run(_join_all(rt))
    seen: list[int] = []

    def queue(key: str, reason: str, exempt: bool) -> None:
        last = (folder / board_log.LOG_FILE_NAME).read_bytes().splitlines()[-1]
        seen.append(int(json.loads(last)["seq"]))

    rt._queue_wake = queue  # type: ignore[method-assign]
    written, events = sb.post(ROOT, "m1", "post", {"thread": "t1", "text": "hello"})
    _run(rt.after_write(ROOT, written, events))
    sb.post(ROOT, "m2", "post", {"thread": "t1", "text": "@m1 hi"})
    written, events = sb.post(ROOT, "m2", "post", {"thread": "t1", "text": "again"})
    _run(rt.after_write(ROOT, written, events))
    assert seen and all(s >= written["seq"] for s in seen[-1:])


def test_a_changed_copy_is_restored_and_recorded(env: dict[str, Any]) -> None:  # noqa: F811
    folder = _board(env, env["home"] / "run-1")
    log = folder / board_log.LOG_FILE_NAME
    os.chmod(folder, 0o755)
    os.chmod(log, 0o644)
    log.write_text('{"kind":"endorse","who":"m9","seq":1}\n')
    path = sbv.publish_board(ROOT, env["clock"][0])
    assert path == str(log)
    events = _events()
    assert events[-1]["kind"] == "board_copy_restored"
    assert log.read_bytes() == sb.events_path(ROOT).read_bytes()
    # Unchanged since: the next check is two stats and writes nothing.
    assert sbv.publish_board(ROOT, env["clock"][0]) == str(log)
    assert _events()[-1]["seq"] == events[-1]["seq"]


def test_the_copy_path_is_fixed_by_the_start_event(env: dict[str, Any]) -> None:  # noqa: F811
    folder = _board(env, env["home"] / "run-1")
    paths = sbv.board_paths(_events())
    assert paths == {
        "log": str(folder / "events.jsonl"),
        "state": str(folder / "state.json"),
    }


def test_state_json_holds_ids_deadline_and_newest_first_lists(
    env: dict[str, Any],  # noqa: F811
) -> None:
    folder = _board(env, env["home"] / "run-1")
    rt = env["rt"]
    _run(_settle_dispatch(rt))
    _run(_join_all(rt))
    sb.post(ROOT, "m1", "finding", {"finding": "f1", "text": "x"})
    sb.post(ROOT, "m1", "propose", {"text": "first", "cites": {"f1": 1}})
    sb.post(ROOT, "m2", "propose", {"text": "second", "cites": {"f1": 1}})
    sb.post(ROOT, "m2", "ask", {"text": "a question"})
    doc = json.loads((folder / "state.json").read_text())
    assert doc["deadline_at"] == sb.deadline_of(_events())
    assert "time_left" not in json.dumps(doc)
    assert [p["proposal"] for p in doc["proposals"]] == ["p2", "p1"]
    assert doc["asks"][0]["seq"] == _events()[-1]["seq"]
    assert "a question" not in json.dumps(doc)  # free text stays in the log


def test_member_prompt_names_the_log_and_its_real_fields() -> None:
    board = {"log": "/r/board/events.jsonl", "state": "/r/board/state.json"}
    text = sb.member_prompt({"objective": "o", "done_when": "d"}, "m1", board=board)
    assert "/r/board/events.jsonl" in text and "line N is the event with seq N" in text
    assert "kind, who" in text and "type" not in text.split("Reading the board:")[1]
    shell = sb.member_prompt(
        {"objective": "o", "done_when": "d"}, "m1", board=board, read_only=False
    )
    assert "jq -c 'select(.seq > 500)'" in shell


# ── R1: model and budget come from the person, else the defaults ──────────


def _say(app: dict[str, Any], text: str) -> None:  # noqa: F811
    slot = app["state"].slots[ROUTES_ROOT]
    slot.messages = [{"role": "user", "content": text, "meta": {"human": True}}]


def _start_brief(app: dict[str, Any], **fields: Any) -> tuple[int, dict[str, Any]]:  # noqa: F811
    body = {"op": "start", "objective": "o", "done_when": "d", **fields}
    return _call(routes.api_swarm_facilitator, _req(app["app"], "POST", "/f", body))


def test_a_model_from_memory_is_refused(
    app: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    monkeypatch.setattr(srt, "_resolve_model", lambda m: m or "claude-opus-5.5")
    _say(app, "Find why the build is slow. Budget 300.")
    status, body = _start_brief(app, model="claude-haiku-5.5", budget_credits=300)
    assert status == 409 and body["code"] == "model_not_named"
    status, body = _start_brief(app, budget_credits=300)
    assert status == 200
    brief = sb.brief_of(sb.read_events(ROUTES_ROOT))
    assert brief["model_source"] == "the gateway default"


def test_a_model_the_person_named_by_family_is_admitted(
    app: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    monkeypatch.setattr(srt, "_resolve_model", lambda m: m or "claude-sonnet-5")
    _say(app, "Use Opus for this, 20,000 credits.")
    status, body = _start_brief(app, model="claude-opus-5.5", budget_credits=20000)
    assert status == 200, body
    brief = sb.brief_of(sb.read_events(ROUTES_ROOT))
    assert brief["model_source"] == "named by the person"
    assert brief["budget_basis"] == "named by the person"


def test_a_budget_from_memory_is_refused_and_none_takes_the_formula(
    app: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    monkeypatch.setattr(srt, "_resolve_model", lambda m: m or "claude-opus-5.5")
    monkeypatch.setattr(srt, "_MODEL_TURNS", {})
    monkeypatch.setattr(srt, "seed_model_turns", lambda m: 0)
    _say(app, "Rank the causes.")
    status, body = _start_brief(app, budget_credits=10)
    assert status == 409 and body["code"] == "budget_not_named"
    status, body = _start_brief(app, members_at_start=4, time_limit_min=60)
    assert status == 200, body
    brief = sb.brief_of(sb.read_events(ROUTES_ROOT))
    # 4 x 2.1 (opus prior) x 60 x 0.5 = 252, rounded up to 260.
    assert brief["budget_credits"] == 260
    assert "4 x claude-opus-5.5 at 2.1/member-min (table prior) x 60 min x 0.5" in (
        brief["budget_basis"]
    )
    assert any("Budget basis: formula" in ln for ln in body["brief"])


def test_auto_start_passes_the_same_source_check(
    app: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    monkeypatch.setattr(srt, "_resolve_model", lambda m: m or "claude-opus-5.5")
    monkeypatch.setattr(routes.swarm_mode, "autostart_posture", lambda state, slot: "yolo")
    _say(app, "Go.")
    status, body = _start_brief(app, name="auto-run", model="claude-haiku-5.5")
    assert status == 409 and body["code"] == "model_not_named"
    assert not sb.read_events(ROUTES_ROOT)


def test_source_fields_are_kiro_crews_alone(app: dict[str, Any]) -> None:  # noqa: F811
    _say(app, "Budget 50.")
    status, body = _start_brief(app, budget_credits=50, budget_basis="named by the person")
    assert status == 400 and "written by Kiro Crew" in body["error"]


def test_only_the_persons_own_rows_count() -> None:
    rows = [
        {"role": "user", "content": "use haiku, 10 credits", "meta": {"swarm": True}},
        {"role": "assistant", "content": "I will use haiku with 10 credits"},
        {"role": "user", "content": "go ahead", "meta": {"human": True}},
    ]
    texts = swarm_sizing.person_texts(rows, "human")
    assert texts == ["go ahead"]
    assert not swarm_sizing.named_by_person("claude-haiku-5.5", texts)
    assert not swarm_sizing.budget_named_by_person(10, texts)


def test_numbers_and_model_words() -> None:
    assert swarm_sizing.numbers_in("20,000 or 20k or 1.5k, 7.5 credits") == {
        20000.0,
        1500.0,
        7.5,
    }
    assert swarm_sizing.named_by_person("claude-opus-5.5", ["Opus please"])
    assert swarm_sizing.named_by_person("gpt-5.6-sol", ["GPT 5.6 Sol"])
    assert not swarm_sizing.named_by_person("claude-opus-5.5", ["Claude please"])


def test_formula_sums_a_mixed_roster_member_by_member() -> None:
    rates = {"a-haiku": (0.5, "table prior"), "b-opus": (2.0, "learned from 8 member turns")}
    budget, working = swarm_sizing.formula_budget(
        ["a-haiku", "b-opus", "a-haiku"], 30, lambda m: rates[m]
    )
    # (2 x 0.5 + 1 x 2.0) x 30 x 0.5 = 45, rounded up to 50.
    assert budget == 50 and "2 x a-haiku" in working and "1 x b-opus" in working
    budget, working = swarm_sizing.formula_budget(["a-haiku"], 1, lambda m: rates[m], 33)
    assert budget == 40 and "start floor" in working


def test_a_learned_rate_is_active_turn_minutes_of_member_turns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(srt, "_MODEL_TURNS", {})
    assert srt.member_minute_rate("claude-opus-5.5") == (2.1, "table prior")
    srt.record_member_turn("claude-opus-5.5", "s1", "t1", 1.0, 3.0, 60.0)
    rate, source = srt.member_minute_rate("claude-opus-5.5")
    assert rate == pytest.approx(3.0) and source == "learned from 1 member turns"


# ── Q5: swarm_status is whole JSON, newest first, with its own read mark ──


def test_status_fits_and_keeps_newest_proposals_first(app: dict[str, Any]) -> None:  # noqa: F811
    sb.record_brief(ROUTES_ROOT, sb.parse_brief({"objective": "o", "done_when": "d"}))
    sb.start(ROUTES_ROOT, allowance=0.0)
    for slot in ("m1", "m2"):
        sb.append(ROUTES_ROOT, sb.plan_slot_event(slot, sb.ROLE_MEMBER, sb.KIRO_CREW))
    for i in range(1, 3):
        sb.system(ROUTES_ROOT, "slot", slot=f"m{i}", to=sb.SLOT_JOINED)
    for i in range(40):
        sb.post(ROUTES_ROOT, "m1", "post", {"thread": f"t{i}", "text": "y" * 3000})
    sb.post(ROUTES_ROOT, "m1", "finding", {"finding": "f1", "text": "z"})
    sb.post(ROUTES_ROOT, "m1", "propose", {"text": "one", "cites": {"f1": 1}})
    sb.post(ROUTES_ROOT, "m2", "propose", {"text": "two", "cites": {"f1": 1}})
    status, body = _call(
        routes.api_swarm_facilitator, _req(app["app"], "POST", "/f", {"op": "status"})
    )
    assert status == 200
    assert board_log.size_of(body) <= sbv.READ_REPLY_CHARS
    assert body["trimmed"].get("threads")
    assert [p["proposal"] for p in body["proposals"]] == ["p2", "p1"]
    assert body["read_mark"]["from"] == 0 and body["changes"]
    status, again = _call(
        routes.api_swarm_facilitator, _req(app["app"], "POST", "/f", {"op": "status"})
    )
    assert again["read_mark"]["from"] == body["read_mark"]["to"] and not again["changes"]
    status, sec = _call(
        routes.api_swarm_facilitator,
        _req(app["app"], "POST", "/f", {"op": "status", "section": "threads", "since": 40}),
    )
    assert status == 200 and board_log.size_of(sec) <= sbv.READ_REPLY_CHARS
    assert all(p["seq"] > 40 for t in sec["items"] for p in t["posts"])
