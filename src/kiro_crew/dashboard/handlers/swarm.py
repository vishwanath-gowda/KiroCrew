"""Swarm mode routes (rfc-swarm-mode.md 5.1, 5.3, 5.4, 5.11, 5.13).

MCP-only (``kirocrew-swarm-board``), under the work-ledger routes' caller gate
(``work_ledger_caller._caller_key``, reused as is):

* ``POST /api/swarm/facilitator`` -- ``swarm_start`` / ``swarm_status`` /
  ``swarm_stop``. The caller must BE a Swarm mode root.
* ``POST /api/swarm/member`` -- ``swarm_read`` / ``swarm_post``. The caller must be a
  session the board names as a member or checker; anyone else gets ``not_a_swarm``.

The Swarm panel's, owner-only with no app caller (``crew_workers._gate``):

* ``GET /api/chat/slots/{slot}/swarm`` -- the board.
* ``POST .../swarm/start`` -- the start gate (a person's press; YOLO and Trust all
  answer tool approvals, not this route).
* ``POST .../swarm/stop``, ``/pause``, ``/resume``, ``/budget``, ``/recruit``.
* ``POST .../swarm/post`` -- the person's post in a board thread (or a new one).

A chat runs one swarm at a time and any number in turn; ``GET ...?run=N`` reads
an earlier run, and every view lists the chat's runs (``runs``).

Every route is refused while the ``swarm_mode`` Feature Preview is off.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import web

from kiro_crew import swarm_board as sb
from kiro_crew import swarm_mode
from kiro_crew.dashboard import swarm_runtime
from kiro_crew.dashboard.swarm_runtime import audit

logger = logging.getLogger(__name__)

CODE_NOT_A_SWARM = "not_a_swarm"


def _json(body: dict[str, Any], status: int = 200) -> web.Response:
    return web.json_response(body, status=status)


def _refuse(code: str, message: str, status: int = 400) -> web.Response:
    return web.json_response({"error": message, "code": code}, status=status)


def _swarm_error(exc: sb.SwarmError) -> web.Response:
    status = (
        409
        if exc.code.startswith("run_")
        or exc.code
        in (
            "already_started",
            "not_proposed",
            "member_cap",
            "board_corrupt",
            "stale_check",
        )
        else 400
    )
    return _refuse(exc.code, exc.message, status)


def _preview_refusal() -> web.Response | None:
    if not swarm_mode.preview_on():
        return _refuse("preview_off", "Swarm mode is a Feature Preview that is off", 404)
    return None


def _runtime(request: web.Request) -> swarm_runtime.SwarmRuntime:
    rt = swarm_runtime.get(request.app["state"])
    assert rt is not None
    if not rt.running:
        rt.start()
    return rt


async def _body(request: web.Request) -> dict[str, Any] | web.Response:
    try:
        raw = await request.json()
    except Exception:
        return _refuse("invalid_json", "the body must be a JSON object")
    if not isinstance(raw, dict):
        return _refuse("invalid_json", "the body must be a JSON object")
    return raw


#: ``{(root, run): ((size, mtime_ns), summary)}``: one line per run for the Runs list.
_RUN_SUMMARIES: dict[tuple[str, int], tuple[tuple[int, int], dict[str, Any]]] = {}


def _run_summary(root: str, run: int) -> dict[str, Any]:
    path = sb.events_path(root, None, run)
    try:
        st = path.stat()
        sig = (st.st_size, st.st_mtime_ns)
    except FileNotFoundError:
        return {"run": run, "state": ""}
    held = _RUN_SUMMARIES.get((root, run))
    if held is not None and held[0] == sig:
        return held[1]
    try:
        events = sb.read_events(root, None, run)
    except sb.SwarmError:
        return {"run": run, "state": "board_corrupt"}
    view = sb.board_view(events, 0.0)
    out = {
        "run": run,
        "state": sb.run_state(events),
        "objective": (view.get("brief") or {}).get("objective", ""),
        "started_at": view.get("started_at"),
        "outcome": view.get("outcome") or {},
        "spend": (view.get("spend") or {}).get("settled"),
    }
    _RUN_SUMMARIES[(root, run)] = (sig, out)
    return out


def _runs(root: str) -> list[dict[str, Any]]:
    """Every run of *root*'s chat, oldest first."""
    return [_run_summary(root, n) for n in sb.run_numbers(root)]


def _view(
    rt: swarm_runtime.SwarmRuntime,
    root: str,
    events: list[dict[str, Any]],
    *,
    run: int | None = None,
) -> dict[str, Any]:
    view = sb.board_view(events, rt.clock())
    runs = _runs(root)
    current = runs[-1]["run"] if runs else 1
    view["runs"] = runs
    view["current_run"] = current
    view["run"] = run or current
    if run is not None and run != current:
        # An earlier run: its board as it ended, nothing live.
        view["start_enabled"] = False
        view["hold"] = {"reasons": [], "owed": 0}
        return view
    ledger = rt.budgets.get(root)
    names = {r["session"]: r["slot"] for r in view.get("slots", []) if r.get("session")}
    if ledger is not None:
        view["spend"] = {
            "settled": round(ledger.settled, 4),
            "in_flight": round(sum(ledger.in_flight.values()), 4),
            "reserve": round(ledger.reserve(), 4),
            "margin": round(ledger.margin, 4),
            "rate": round(ledger.rate, 4),
            "over": round(ledger.over, 4),
            "running": sorted(ledger.in_flight),
            "by": {
                (sb.FACILITATOR if k == root else names.get(k, k)): round(v, 4)
                for k, v in ledger.settled_by.items()
            },
        }
    view["start_enabled"] = swarm_runtime.START_ENABLED
    rec = swarm_runtime.swarm_hold.record(root)
    view["hold"] = {
        "reasons": sorted((rec or {}).get("reasons") or {}),
        "owed": len((rec or {}).get("owed") or []),
    }
    for row in view.get("slots", []):
        row["dispatch_note"] = rt.dispatch_refusals.get((root, row["slot"]), "")
    return view


# ── MCP routes ────────────────────────────────────────────────────────────


async def api_swarm_facilitator(request: web.Request) -> web.Response:
    """POST /api/swarm/facilitator -- the facilitator's start (record), status, stop."""
    from kiro_crew.dashboard.handlers.work_ledger_caller import _caller_key

    refused = _preview_refusal()
    if refused is not None:
        return refused
    key, refusal = await _caller_key(request, "swarm_facilitator")
    if refusal is not None:
        return refusal
    assert key is not None
    state = request.app["state"]
    slot = state.get_slot(key)
    if not swarm_mode.slot_is_swarm_root(slot):
        audit(key, "facilitator_call", "denied", CODE_NOT_A_SWARM)
        return _refuse(CODE_NOT_A_SWARM, "only a Swarm mode chat's facilitator may call this", 403)
    root = slot.key
    body = await _body(request)
    if isinstance(body, web.Response):
        return body
    op = body.pop("op", "")
    rt = _runtime(request)
    try:
        if op == "start":
            brief = sb.parse_brief(body)
            await rt.settle_ended(root)
            await rt.call(root, sb.record_brief, brief)
            rt.track(root)
            audit(root, "brief", "ok", f"style={brief.style}")
            return _json(
                {
                    "ok": True,
                    "state": sb.STATE_PROPOSED,
                    "brief": brief.text_lines(),
                    "next": "Nothing runs yet. Ask the person to check the brief on the Swarm "
                    "panel and press Start.",
                }
            )
        if op == "status":
            note = body.get("note")
            if note:
                written, events = await rt.call(
                    root,
                    sb.append,
                    {
                        "kind": "note",
                        "who": sb.FACILITATOR,
                        "text": sb._text(note, "note", sb.MAX_TEXT_CHARS),
                    },
                    check=lambda ev: sb._require_writable(ev, rt.clock()) and None,
                )
                if written:
                    await rt.after_write(root, written[-1], events)
            events = await rt.events(root)
            if not events:
                return _refuse("not_started", "no brief yet; call swarm_start", 404)
            return _json(sb.board_view(events, rt.clock()))
        if op == "stop":
            reason = str(body.get("reason") or "stopped by the facilitator")[:480]
            done = await rt.finish(root, sb.STATE_STOPPED, reason, who=sb.FACILITATOR)
            return _json({"ok": True, "stopped": done})
    except sb.SwarmError as exc:
        audit(root, f"facilitator_{op}", "denied", exc.code)
        return _swarm_error(exc)
    return _refuse("invalid_value", "op must be start, status or stop")


async def api_swarm_member(request: web.Request) -> web.Response:
    """POST /api/swarm/member -- a member's (or checker's) read and post."""
    from kiro_crew.dashboard.handlers.work_ledger_caller import _caller_key

    refused = _preview_refusal()
    if refused is not None:
        return refused
    key, refusal = await _caller_key(request, "swarm_member")
    if refusal is not None:
        return refusal
    assert key is not None
    state = request.app["state"]
    rt = _runtime(request)
    slot = state.get_slot(key)
    skey = getattr(slot, "key", key)
    root = rt.root_of_member(skey) or rt.root_of_member(key)
    if not root:
        # Not in the live index: look the board up from disk (a just-dispatched member).
        for r in sb.list_board_roots():
            try:
                if sb.slot_for_session(await rt.events(r), skey):
                    root = r
                    break
            except sb.SwarmError:
                continue
    if not root:
        audit(skey, "member_call", "denied", CODE_NOT_A_SWARM)
        return _refuse(CODE_NOT_A_SWARM, "this session is not a member of a swarm run", 403)
    body = await _body(request)
    if isinstance(body, web.Response):
        return body
    op = body.pop("op", "")
    try:
        row = await rt.call(root, sb.join, skey)
        sid = row["slot"]
        if op == "read":
            events = await rt.events(root)
            view = sb.board_view(events, rt.clock())
            changes = sb.changes_for(events, sid)
            await rt.call(root, sb.mark_read, sid)
            view.pop("brief_lines", None)
            return _json({"you": sid, "role": row["role"], "changes": changes, **view})
        if op == "post":
            kind = str(body.pop("kind", "") or "")
            async with rt.lock(root):
                written, events = await rt.call(root, sb.post, sid, kind, body)
            await rt.after_write(root, written, events)
            extra: dict[str, Any] = {}
            if kind == "recruit":
                brief = sb.brief_of(events) or {}
                if brief.get("style") == sb.STYLE_RESEARCH:
                    extra["recruit"] = "shown to the person, who decides with Add member"
                    await rt.wake_facilitator(root, f"member {sid} asks for one more member")
                else:
                    extra["recruit"] = await rt.recruit(root, int(written["seq"]), sid)
            return _json(
                {
                    "ok": True,
                    "you": sid,
                    "seq": written.get("seq"),
                    **{k: written[k] for k in ("version", "proposal") if k in written},
                    **extra,
                }
            )
    except sb.SwarmError as exc:
        audit(root, f"member_{op or 'call'}", "denied", f"{exc.code}")
        try:
            if exc.code not in ("not_a_swarm", "board_corrupt"):
                who = (sb.slot_for_session(await rt.events(root), skey) or {}).get("slot") or skey
                await rt.call(root, sb.system, "refused", what=f"{op} by {who}", reason=exc.code)
        except sb.SwarmError:
            pass
        return _swarm_error(exc)
    return _refuse("invalid_value", "op must be read or post")


# ── the Swarm panel's routes ──────────────────────────────────────────────


async def _panel_gate(request: web.Request, operation: str) -> tuple[str, web.Response | None]:
    from kiro_crew.dashboard.handlers.crew_workers import _gate

    refused = await _gate(request, operation)
    if refused is not None:
        return "", refused
    pre = _preview_refusal()
    if pre is not None:
        return "", pre
    root = request.match_info.get("slot", "")
    slot = request.app["state"].get_slot(root)
    if not swarm_mode.slot_is_swarm_root(slot):
        return "", _refuse(CODE_NOT_A_SWARM, "that session is not a Swarm mode chat", 404)
    return root, None


async def api_chat_swarm(request: web.Request) -> web.Response:
    """GET /api/chat/slots/{slot}/swarm -- the board of Swarm mode chat *slot*."""
    root, refused = await _panel_gate(request, "swarm.read")
    if refused is not None:
        return refused
    rt = _runtime(request)
    raw_run = request.query.get("run", "")
    run: int | None = None
    if raw_run:
        if not raw_run.isdigit() or int(raw_run) not in sb.run_numbers(root):
            return _refuse("unknown_run", "this chat has no such run", 404)
        run = int(raw_run)
    try:
        if run is not None and run != (sb.run_numbers(root) or [1])[-1]:
            events = await asyncio.to_thread(sb.read_events, root, None, run)
        else:
            events = await rt.events(root)
    except sb.BoardCorrupt as exc:
        return _json({"exists": True, "state": "board_corrupt", "error": exc.message})
    if events and run is None:
        rt.track(root)
    view = await asyncio.to_thread(lambda: _view(rt, root, events, run=run))
    if not view.get("exists") and len(view.get("runs") or []) > 1:
        view["exists"] = True  # a next run opened and waits for its brief
        view["state"] = ""
    return _json(view)


def _allowance(root: str) -> float:
    """Two facilitator turns at this chat's measured cost, at least the floor (5.4)."""
    try:
        from kiro_crew.dashboard.handlers.usage_spend import slot_turn_usage

        rows = [r for r in slot_turn_usage(root, 1.0) if isinstance(r.get("credits"), (int, float))]
        per = sum(float(r["credits"]) for r in rows) / len(rows) if rows else 0.0
    except Exception:
        per = 0.0
    return max(sb.ALLOWANCE_FLOOR, sb.ALLOWANCE_TURNS * per)


async def api_chat_swarm_start(request: web.Request) -> web.Response:
    """POST .../swarm/start -- the person's Start (optionally with an edited brief)."""
    root, refused = await _panel_gate(request, "swarm.start")
    if refused is not None:
        return refused
    if not swarm_runtime.START_ENABLED:
        audit(root, "start", "denied", "start_not_enabled")
        return _refuse(
            "start_not_enabled", "Start is not enabled in this build step (rfc 5.10a)", 409
        )
    from kiro_crew.dashboard import session_control as sc

    await sc.prewarm_enabled_check()
    if not sc.session_control_enabled():
        audit(root, "start", "denied", "session_control_disabled")
        return _refuse(
            "session_control_disabled",
            "Swarm mode needs Settings > Agent > Session control (agent.session_control) on",
            409,
        )
    state = request.app["state"]
    why = swarm_runtime.backend_refusal(state, state.get_slot(root))
    if why:
        audit(root, "start", "denied", "backend")
        return _refuse("backend_not_accepted", why, 409)
    body = await _body(request)
    if isinstance(body, web.Response):
        return body
    rt = _runtime(request)
    try:
        if isinstance(body.get("brief"), dict):
            events = await rt.events(root)
            if sb.run_state(events) != sb.STATE_PROPOSED:
                raise sb.SwarmError("not_proposed", "no brief waits for Start")
            merged = {**(sb.brief_of(events) or {}), **body["brief"]}
            await rt.call(root, sb.record_brief, sb.parse_brief(merged))
        allowance = await asyncio.to_thread(_allowance, root)
        brief = sb.parse_brief(sb.brief_of(await rt.events(root)) or {})
        floor = swarm_runtime.smallest_budget(brief, allowance)
        if brief.budget_credits is not None and brief.budget_credits <= floor:
            audit(root, "start", "denied", "budget_too_small")
            return _refuse(
                "budget_too_small",
                f"a budget of {brief.budget_credits:g} credits cannot admit one member turn: the "
                f"facilitator's closeout allowance ({allowance:g}) plus the reserve for one running "
                f"turn ({floor - allowance:g}) is {floor:g}. Set the budget above {floor:g}, and "
                f"about {floor - allowance:g} more for each member that should run at once.",
                409,
            )
        async with rt.lock(root):
            await rt.call(root, sb.start, allowance=allowance, now=rt.clock())
    except sb.SwarmError as exc:
        audit(root, "start", "denied", exc.code)
        return _swarm_error(exc)
    rt.track(root)
    audit(root, "start", "ok", "person pressed Start")
    await rt.tick_root(root)
    events = await rt.events(root)
    return _json({"ok": True, **_view(rt, root, events)})


async def api_chat_swarm_stop(request: web.Request) -> web.Response:
    root, refused = await _panel_gate(request, "swarm.stop")
    if refused is not None:
        return refused
    rt = _runtime(request)
    done = await rt.finish(root, sb.STATE_STOPPED, "stopped by the person", who=sb.PERSON)
    return _json({"ok": True, "stopped": done})


async def api_chat_swarm_pause(request: web.Request) -> web.Response:
    root, refused = await _panel_gate(request, "swarm.pause")
    if refused is not None:
        return refused
    rt = _runtime(request)
    events = await rt.events(root)
    if sb.run_state(events) not in sb.LIVE_STATES:
        return _refuse("not_running", "the swarm is not running", 409)
    await rt.pause(root)
    return _json({"ok": True})


async def api_chat_swarm_resume(request: web.Request) -> web.Response:
    root, refused = await _panel_gate(request, "swarm.resume")
    if refused is not None:
        return refused
    rt = _runtime(request)
    if sb.run_state(await rt.events(root)) not in sb.LIVE_STATES:
        return _refuse("not_running", "the swarm is not running", 409)
    if "person" not in ((swarm_runtime.swarm_hold.record(root) or {}).get("reasons") or {}):
        return _refuse("not_paused", "the swarm is not paused", 409)
    await rt.resume(root)
    return _json({"ok": True})


async def api_chat_swarm_budget(request: web.Request) -> web.Response:
    root, refused = await _panel_gate(request, "swarm.budget")
    if refused is not None:
        return refused
    body = await _body(request)
    if isinstance(body, web.Response):
        return body
    to = body.get("to")
    if isinstance(to, bool) or not isinstance(to, (int, float)):
        return _refuse("invalid_value", "to must be a number")
    out = await _runtime(request).raise_budget(root, float(to))
    return _json(out, 200 if out.get("ok") else 409)


async def api_chat_swarm_recruit(request: web.Request) -> web.Response:
    """POST .../swarm/recruit -- research mode's Add member (the person's button)."""
    root, refused = await _panel_gate(request, "swarm.recruit")
    if refused is not None:
        return refused
    body = await _body(request)
    if isinstance(body, web.Response):
        return body
    rt = _runtime(request)
    events = await rt.events(root)
    if (sb.brief_of(events) or {}).get("style") != sb.STYLE_RESEARCH:
        return _refuse("free_mode", "in free mode the members decide recruits", 409)
    if sb.run_state(events) not in sb.LIVE_STATES:
        return _refuse("not_running", "the swarm is not running", 409)
    seq = body.get("recruit")
    out = await rt.recruit(root, int(seq) if isinstance(seq, int) else 0, sb.PERSON)
    return _json(out, 200 if out.get("ok") else 409)


async def api_chat_swarm_post(request: web.Request) -> web.Response:
    """POST .../swarm/post -- the person's post in a board thread, or a new thread.

    Body ``{"thread": id, "text": ..., "title"?: ...}``, or ``{"note": text}`` for
    a note to every member (the queue the facilitator relays asks and answers in).
    Refused like a member's post (before Start, at the budget, after the end),
    audited either way. It wakes the thread's members, or every member for a new
    thread or a note.
    """
    root, refused = await _panel_gate(request, "swarm.post")
    if refused is not None:
        return refused
    body = await _body(request)
    if isinstance(body, web.Response):
        return body
    rt = _runtime(request)
    try:
        if "note" in body:
            text = sb._text(body.get("note"), "note", sb.MAX_TEXT_CHARS)
            async with rt.lock(root):
                notes, events = await rt.call(
                    root,
                    sb.append,
                    {"kind": "note", "who": sb.PERSON, "text": text},
                    check=lambda ev: sb._require_writable(ev, rt.clock()) and None,
                )
            audit(root, "note", "ok", "")
            await rt.after_write(root, notes[-1], events)
            return _json({"ok": True, "seq": notes[-1].get("seq")})
        async with rt.lock(root):
            written, events = await rt.call(
                root,
                sb.person_post,
                body.get("thread"),
                body.get("text"),
                title=body.get("title"),
                now=rt.clock(),
            )
    except sb.SwarmError as exc:
        audit(root, "post", "denied", exc.code)
        return _swarm_error(exc)
    audit(root, "post", "ok", f"thread {written.get('thread')}")
    await rt.after_write(root, written, events)
    return _json({"ok": True, "seq": written.get("seq"), "thread": written.get("thread")})
