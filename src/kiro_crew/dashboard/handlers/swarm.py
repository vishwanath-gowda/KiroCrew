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

A chat may run several swarms at once (up to ``agent.swarm_max_live_runs``) beside
the facilitator's workers. Every panel route acts on the run its ``run`` names (in
the body, or the query for the GET), else the chat's newest run; every view lists
the chat's runs (``runs``), its workers (read from the facilitator's own work
ledger) and the chat's total spend.

Every route is refused while the ``swarm_mode`` Feature Preview is off.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import functools
import logging
import re
import time
import weakref
from collections.abc import AsyncIterator, Awaitable
from pathlib import Path
from typing import Any, Final

from aiohttp import web

from kiro_crew import swarm_board as sb
from kiro_crew import swarm_board_views as sbv
from kiro_crew import swarm_board_log as board_log
from kiro_crew import swarm_mode, swarm_plan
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
            "swarm_cap",
            "name_required",
            "name_taken",
            "name_set",
            "board_corrupt",
            "stale_check",
        )
        else 404 if exc.code == "unknown_run" else 400
    )
    return _refuse(exc.code, exc.message, status)


async def _model_refusal(
    request: web.Request, chat_slot: Any, brief: sb.Brief
) -> web.Response | None:
    """Refuse a brief naming a model this login does not offer (``model_unavailable``).

    The same check a per-role model pin gets (``core_config_models._validate_role_model``):
    the advertised models of the backend the members would run on, accepting when
    nothing has been advertised yet (entitlement unknown), as that check does.
    """
    names = brief.models()
    if not names:
        return None
    from kiro_crew.dashboard.handlers.core import _validate_role_model

    state = request.app["state"]
    backend, _ = swarm_runtime.resolved_backend(state, chat_slot)
    for name in names:
        try:
            why = _validate_role_model(name, request, backend=backend or "", wire_folds=True)
            if asyncio.iscoroutine(why):
                why = await why
        except Exception:
            logger.debug("swarm: model check for %s failed", name, exc_info=True)
            why = None
        if why:
            return _refuse("model_unavailable", f"model {name}: {why}", 400)
    return None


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


#: ``{board key: ((size, mtime_ns), summary)}``: one line per run for the Runs list.
_RUN_SUMMARIES: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}


def _run_summary(key: str) -> dict[str, Any]:
    run = sb.run_of(key)
    path = sb.events_path(key)
    try:
        st = path.stat()
        sig = (st.st_size, st.st_mtime_ns)
    except FileNotFoundError:
        return {"run": run, "state": ""}
    held = _RUN_SUMMARIES.get(key)
    if held is not None and held[0] == sig:
        return held[1]
    try:
        events = sb.read_events(key)
    except sb.SwarmError:
        return {"run": run, "state": "board_corrupt"}
    view = sb.board_view(events, 0.0)
    out = {
        "run": run,
        "state": sb.display_state(events),
        "objective": (view.get("brief") or {}).get("objective", ""),
        "name": (view.get("brief") or {}).get("name", ""),
        "started_at": view.get("started_at"),
        "outcome": view.get("outcome") or {},
        "spend": (view.get("spend") or {}).get("settled"),
        "members": [
            {
                "slot": r["slot"],
                "state": r["state"],
                "session": r["session"],
                "role": r["role"],
                "name": r.get("name") or "",
            }
            for r in view.get("slots") or []
        ],
    }
    _RUN_SUMMARIES[key] = (sig, out)
    return out


def _runs(rt: swarm_runtime.SwarmRuntime, root: str) -> list[dict[str, Any]]:
    """Every run of *root*'s chat, oldest first; a live run's spend from its ledger."""
    out = []
    for key in sb.board_keys(root):
        row = dict(_run_summary(key))
        ledger = rt.budgets.get(key)
        if ledger is not None:
            row["spend"] = round(ledger.settled + sum(ledger.in_flight.values()), 4)
        out.append(row)
    return out


def max_live_runs() -> int:
    """``agent.swarm_max_live_runs``: runs proposed or live at once in one chat."""
    try:
        from kiro_crew.config.loader import KiroCrewConfig

        value = int(KiroCrewConfig.load().agent.swarm_max_live_runs)
    except Exception:
        value = sb.DEFAULT_MAX_LIVE_RUNS
    return max(1, min(value, 6))


def _usage_total(
    key: str, since: float | None = None, days: float = 31.0, *, strict: bool = False
) -> float:
    """*key*'s billed credits from the usage log (since *since*, when given).

    *strict* raises on an unreadable shard or shard folder instead of reading it as
    no rows (the daily ceiling's admission must not undercount).
    """
    from datetime import datetime

    from kiro_crew.dashboard.handlers.usage import slot_turn_usage

    total = 0.0
    for row in slot_turn_usage(key, days, strict=strict):
        if not isinstance(row.get("credits"), (int, float)):
            continue
        if since is not None:
            try:
                ts = datetime.fromisoformat(str(row.get("ts") or "").replace("Z", "+00:00"))
            except ValueError:
                continue
            if ts.timestamp() < since:
                continue
        total += float(row["credits"])
    return total


# ── the daily credit ceiling ──────────────────────────────────────────────

#: How long the panel's "spent today" figure is reused. Admission never reuses it:
#: every check reads fresh, and a settle, a start or a dispatch drops the cached
#: figure (``swarm_mode.invalidate_daily``).
DAILY_CACHE_SECS: float = 30.0


class CeilingUnknown(Exception):
    """Something the daily ceiling must count could not be read: admission refuses."""


def daily_ceiling(*, strict: bool = False) -> float:
    """``agent.swarm_daily_credit_ceiling`` (0 = off).

    *strict* (admission) raises :class:`CeilingUnknown` when the setting cannot be
    read; otherwise (the panel) the default stands in.
    """
    try:
        from kiro_crew.config.loader import KiroCrewConfig

        value = float(KiroCrewConfig.load().agent.swarm_daily_credit_ceiling)
    except Exception as exc:
        if strict:
            raise CeilingUnknown("the daily ceiling setting could not be read") from exc
        value = 200000.0
    return max(0.0, value)


def worker_reserve(*, strict: bool = False) -> float:
    """``agent.swarm_worker_reserve_credits``: what each open swarm worker is held at.

    *strict* (admission) raises :class:`CeilingUnknown` when the setting cannot be read.
    """
    try:
        from kiro_crew.config.loader import KiroCrewConfig

        value = float(KiroCrewConfig.load().agent.swarm_worker_reserve_credits)
    except Exception as exc:
        if strict:
            raise CeilingUnknown("the worker reserve setting could not be read") from exc
        value = 2000.0
    return max(0.0, value)


def _utc_day_start(now: float) -> float:
    return float(int(now // 86400) * 86400)


def live_session_keys(state: Any, root: str, *, strict: bool = False) -> set[str]:
    """Every live session *root*'s chat created. Call it on the event loop, which owns
    ``state._slots``. *strict* (admission) raises :class:`CeilingUnknown` on a failed scan.
    """
    keys: set[str] = set()
    try:
        for slot in list(getattr(state, "_slots", {}).values()):
            if str(getattr(slot, "_created_by", "") or "") == root:
                keys.add(str(getattr(slot, "key", "")))
    except Exception as exc:
        if strict:
            raise CeilingUnknown("the chat's live sessions could not be read") from exc
        logger.debug("swarm: live sessions of %s not read", root, exc_info=True)
    keys.discard("")
    return keys


#: The daily figure's cache key: the ceiling counts the whole gateway, not one chat.
GATEWAY_DAILY_KEY: str = "*gateway*"


def swarm_chats(root: str = "") -> list[str]:
    """Every Swarm mode chat on this gateway with a board, and *root*'s own. Blocking."""
    chats = set(sb.list_board_roots())
    if root:
        chats.add(sb.chat_of(root))
    return sorted(chats)


def live_sessions_by_creator(state: Any, *, strict: bool = False) -> dict[str, set[str]]:
    """``{creator chat: live session keys}`` over every live slot. On the event loop,
    which owns ``state._slots``. *strict* raises :class:`CeilingUnknown` on a failed scan.
    """
    out: dict[str, set[str]] = {}
    try:
        for slot in list(getattr(state, "_slots", {}).values()):
            creator = str(getattr(slot, "_created_by", "") or "")
            key = str(getattr(slot, "key", "") or "")
            if creator and key:
                out.setdefault(creator, set()).add(key)
    except Exception as exc:
        if strict:
            raise CeilingUnknown("the chat's live sessions could not be read") from exc
        logger.debug("swarm: live sessions not read", exc_info=True)
    return out


def _chat_session_keys(
    state: Any, root: str, *, strict: bool = False, live: set[str] | None = None
) -> set[str]:
    """The orchestrator, every member session any run opened, and every worker attempt.

    Workers count by every binding a work item had (its retired bindings too) and by
    every live session the chat created, so a redispatch keeps the earlier attempt's spend.
    *live* is that live-session set, taken on the event loop; without it the scan runs here.
    """
    from kiro_crew.dashboard.handlers import work_ledger as ledger_routes

    keys = {root}
    for key in sb.board_keys(root):
        try:
            events = sb.read_events(key)
        except sb.SwarmError as exc:
            if strict:
                raise CeilingUnknown(f"run {sb.run_of(key)}'s board could not be read") from exc
            continue
        keys.update(
            str(ev["session"])
            for ev in events
            if ev.get("kind") == "slot" and isinstance(ev.get("session"), str) and ev["session"]
        )
    try:
        for it in ledger_routes.list_own_items(root):
            if it.worker_session_key:
                keys.add(it.worker_session_key)
            for old in it.retired_bindings or []:
                if isinstance(old, dict) and old.get("worker_session_key"):
                    keys.add(str(old["worker_session_key"]))
    except Exception as exc:
        if strict:
            raise CeilingUnknown("the chat's work ledger could not be read") from exc
        logger.debug("swarm: no work ledger read for %s", root, exc_info=True)
    keys.update(live if live is not None else live_session_keys(state, root, strict=strict))
    keys.discard("")
    return keys


def daily_spend(
    root: str,
    now: float | None = None,
    *,
    fresh: bool = False,
    state: Any = None,
    live: dict[str, set[str]] | set[str] | None = None,
) -> float:
    """Credits every Swarm mode chat on this gateway spent since 00:00 UTC: each
    orchestrator, its members and its workers. Blocking.

    *live* is :func:`live_sessions_by_creator`'s snapshot (a bare set counts as
    *root*'s own chat's). A usage read that fails is not counted as zero: it
    raises, and admission refuses.
    """
    import time as _time

    t = float(now if now is not None else _time.time())
    held = swarm_mode.daily_cached(GATEWAY_DAILY_KEY)
    if not fresh and held is not None and t - held[0] < DAILY_CACHE_SECS:
        return held[1]
    since = _utc_day_start(t)
    own = sb.chat_of(root)
    by: dict[str, set[str]] | None = {own: live} if isinstance(live, set) else live
    keys: set[str] = set()
    for chat in swarm_chats(own):
        keys |= _chat_session_keys(
            state, chat, strict=fresh, live=(by.get(chat, set()) if by is not None else None)
        )
    total = 0.0
    for key in sorted(keys):
        try:
            total += _usage_total(key, since, days=1.0, strict=fresh)
        except OSError as exc:
            raise CeilingUnknown("a usage shard could not be read") from exc
    swarm_mode.daily_store(GATEWAY_DAILY_KEY, t, round(total, 4))
    return round(total, 4)


def _chat_open_workers(root: str) -> int:
    """Open worker items of *root*'s chat: every nonterminal item of its own ledger,
    bound or not, marked or not, once per item id. Fails closed: a ledger or dispatch
    record that cannot be read, or holds malformed data, raises :class:`CeilingUnknown`.

    The dispatch record (``sb.dispatched_items``) is attribution only; it never
    decides whether an item counts, so a create that survived a restart its record
    append did not is still counted.
    """
    from kiro_crew.dashboard.handlers import work_ledger as ledger_routes

    try:
        items = ledger_routes.list_own_items(root, strict=True, open_only=True)
    except Exception as exc:
        raise CeilingUnknown("the chat's work ledger could not be read") from exc
    try:
        sb.dispatched_items(root, strict=True)
    except sb.SwarmError as exc:
        raise CeilingUnknown("the chat's dispatch record could not be read") from exc
    return len({it.item_id for it in items})


def _open_workers(root: str) -> int:
    """Open worker items of every Swarm mode chat on this gateway (see
    :func:`_chat_open_workers`). Raises :class:`CeilingUnknown` on a failed read."""
    return sum(_chat_open_workers(chat) for chat in swarm_chats(root))


def live_reserve(rt: Any, root: str, *, exclude: str = "", strict: bool = False) -> float:
    """The unspent budget of every other live run on this gateway (in credits). Blocking.

    Every Swarm mode chat's runs, *exclude* aside. *strict* (admission) raises
    :class:`CeilingUnknown` for a board it cannot read, which may be a live run's
    whole budget.
    """
    total = 0.0
    keys = [k for chat in swarm_chats(root) for k in sb.board_keys(chat)]
    for key in keys:
        if key == exclude:
            continue
        try:
            events = sb.read_events(key)
        except sb.SwarmError as exc:
            if strict:
                raise CeilingUnknown(f"run {sb.run_of(key)}'s board could not be read") from exc
            continue
        if sb.run_state(events) not in sb.LIVE_STATES:
            continue
        budget = sb.budget_of(events)
        if budget is None:
            continue
        ledger = getattr(rt, "budgets", {}).get(key)
        settled = (ledger.settled + sum(ledger.in_flight.values())) if ledger else 0.0
        total += max(0.0, float(budget) - settled)
    return total


def ceiling_refusal_text(
    root: str,
    add: float | None = 0.0,
    *,
    what: str,
    reserved: float | None = None,
    state: Any = None,
    rt: Any = None,
    exclude: str = "",
    live: dict[str, set[str]] | set[str] | None = None,
) -> str:
    """Why *what* would pass the gateway's daily credit ceiling, or ``""``. Blocking.

    The ceiling counts every Swarm mode chat on this gateway: what they spent today
    (read fresh), plus *reserved* (the unspent budget of every other live run), plus
    each open swarm worker at ``agent.swarm_worker_reserve_credits`` (every
    nonterminal item of each chat's own ledger), plus *add* (the new run's budget). Still
    best-effort: a turn already running can go over.
    """
    try:
        ceiling = daily_ceiling(strict=True)
        if ceiling <= 0:
            return ""
        spent = daily_spend(root, fresh=True, state=state, live=live)
        if reserved is None:
            reserved = live_reserve(rt, root, exclude=exclude, strict=True)
        per_worker = worker_reserve(strict=True)
        workers = _open_workers(sb.chat_of(root)) * per_worker
        if add is None:  # a dispatch: the new worker is held at the reserve too
            add = per_worker
    except Exception as exc:
        # Fail closed: what the ceiling must count is unknown (the setting, a board,
        # the work ledger or a usage shard could not be read).
        logger.warning("swarm: the daily ceiling could not be checked for %s", root, exc_info=True)
        why = str(exc) if isinstance(exc, CeilingUnknown) else "today's spend could not be read"
        return f"{what} is refused: {why}, so the daily ceiling cannot be checked"
    add = float(add or 0.0)
    committed = spent + reserved + workers
    if committed + max(0.0, add) <= ceiling and committed < ceiling:
        return ""
    return (
        f"{what} is refused: this gateway's Swarm mode chats spent {spent:g} credits today "
        "(UTC), other live "
        f"runs hold {reserved:g} of unspent budget and open workers {workers:g}, against a "
        f"daily ceiling of {ceiling:g} (agent.swarm_daily_credit_ceiling)"
        + (f"; this run's budget of {add:g} would pass it" if add else "")
    )


# ── one admission at a time, gateway-wide ────────────────────────────────

_ADMISSION_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
    weakref.WeakKeyDictionary()
)
#: The chats whose admission the current ``work_ledger_record`` request holds: an
#: admitted create keeps the admission lock until its item is written and the request
#: ends, so the item itself is the reservation and no other admission sees a gap.
_HELD_DISPATCHES: contextvars.ContextVar[list[tuple[str, bool]] | None] = contextvars.ContextVar(
    "swarm_held_dispatches", default=None
)
#: The ceiling check each chat has in flight. A check that timed out keeps its thread
#: until its read returns; the chat's next admission is refused meanwhile, so a stuck
#: filesystem holds one executor thread per chat, not one per retry.
_CHECKS: dict[str, asyncio.Future[str]] = {}


#: How long an admission waits for the gateway's admission lock, and how long its
#: ceiling check may take, before it is refused (a stuck read holds no one for long).
ADMISSION_WAIT_SECS: float = 30.0
ADMISSION_CHECK_SECS: float = 20.0


def admission_lock() -> asyncio.Lock:
    """The gateway's one admission lock (per event loop). Every credit-committing
    admission (Start, auto-start, ``swarm_start``'s check, ``work_dispatch``) holds it
    across its ceiling check and the write that records its reservation.
    """
    loop = asyncio.get_running_loop()
    lk = _ADMISSION_LOCKS.get(loop)
    if lk is None:
        lk = _ADMISSION_LOCKS[loop] = asyncio.Lock()
    return lk


async def _acquire_admission() -> bool:
    """Take :func:`admission_lock` within :data:`ADMISSION_WAIT_SECS`; ``False`` if not."""
    try:
        await asyncio.wait_for(admission_lock().acquire(), ADMISSION_WAIT_SECS)
    except TimeoutError:
        logger.warning("swarm: the admission lock was busy for %ss", ADMISSION_WAIT_SECS)
        return False
    return True


@contextlib.asynccontextmanager
async def admission() -> AsyncIterator[bool]:
    """Hold :func:`admission_lock`; yields ``False`` (nothing held) when it was not
    free within :data:`ADMISSION_WAIT_SECS`, and the caller refuses."""
    if not await _acquire_admission():
        yield False
        return
    try:
        yield True
    finally:
        admission_lock().release()


def _busy_text(what: str) -> str:
    return (
        f"{what} is refused: another admission on this gateway is still checking the daily "
        "ceiling; try again shortly"
    )


def _created_item_id(resp: web.Response) -> str:
    try:
        body = json.loads(resp.text or "{}")
    except (ValueError, TypeError):
        return ""
    item = body.get("item") if isinstance(body, dict) else None
    return str((item or {}).get("item_id") or "") if isinstance(item, dict) else ""


async def holding_dispatch_reservations(run: Awaitable[web.Response]) -> web.Response:
    """Await *run* (one ``work_ledger_record`` request). A create it admits holds the
    admission lock until it returns, by when the item is on the ledger (or the request
    failed); the ledger item is what the ceiling counts. The created id is then
    recorded as a dispatch's, for attribution only.
    """
    held: list[tuple[str, bool]] = []
    token = _HELD_DISPATCHES.set(held)
    resp: web.Response | None = None
    try:
        resp = await run
        return resp
    finally:
        _HELD_DISPATCHES.reset(token)
        if held:
            admission_lock().release()
            item_id = _created_item_id(resp) if resp is not None and resp.status == 200 else ""
            for chat, attribute in held:
                swarm_mode.invalidate_daily(chat)
                if not item_id or not attribute:
                    continue  # a plain create is counted, never attributed to a dispatch
                try:
                    await asyncio.to_thread(sb.record_dispatched_item, chat, item_id)
                except Exception:
                    logger.warning("swarm: dispatch %s not recorded", item_id, exc_info=True)


def _settle_check(chat: str, task: asyncio.Future[str]) -> None:
    if _CHECKS.get(chat) is task:
        _CHECKS.pop(chat, None)
    if not task.cancelled():
        task.exception()  # retrieved: a check that timed out may still fail later


async def ceiling_refusal(
    root: str,
    add: float | None,
    *,
    what: str,
    state: Any,
    rt: Any,
    exclude: str = "",
) -> str:
    """:func:`ceiling_refusal_text` off the loop, with the live sessions read on the loop.

    *add* ``None`` holds one swarm worker at the reserve (a dispatch). The caller
    holds :func:`admission_lock`. A check past :data:`ADMISSION_CHECK_SECS` refuses.
    """
    try:
        live = live_sessions_by_creator(state, strict=True)
    except CeilingUnknown as exc:
        logger.warning("swarm: the daily ceiling could not be checked for %s", root, exc_info=True)
        return f"{what} is refused: {exc}, so the daily ceiling cannot be checked"
    chat = sb.chat_of(root)
    prev = _CHECKS.get(chat)
    if prev is not None and not prev.done():
        return (
            f"{what} is refused: an earlier daily ceiling check of this chat is still "
            "reading, so it cannot be checked"
        )
    task = asyncio.ensure_future(
        asyncio.to_thread(
            functools.partial(
                ceiling_refusal_text,
                root,
                add,
                what=what,
                state=state,
                rt=rt,
                exclude=exclude,
                live=live,
            )
        )
    )
    _CHECKS[chat] = task
    task.add_done_callback(functools.partial(_settle_check, chat))
    try:
        return await asyncio.wait_for(asyncio.shield(task), ADMISSION_CHECK_SECS)
    except TimeoutError:
        logger.warning("swarm: the daily ceiling check for %s timed out", root)
        return (
            f"{what} is refused: the daily ceiling check took longer than "
            f"{ADMISSION_CHECK_SECS:g}s, so it cannot be checked"
        )


async def arm_goal_patrol(state: Any, root: str, source: str) -> str:
    """Leave a Swarm mode chat that holds a standing goal with Conductor mode's patrol.

    The goal is the chat's work-ledger goal (``work_ledger_record action=goal``);
    the patrol is :func:`conductor_patrol.ensure_patrol`, unchanged, the same loop a
    bind arms. It wakes the orchestrator on worker reports and on its timer while
    it holds open items; run ends wake it too (``SwarmRuntime.finish``), and each
    one re-arms the patrol if the system had ended it. A chat with no ledger, or a
    loop a person stopped, gets nothing. Never raises; answers the outcome.
    """
    from kiro_crew import conductor_patrol
    from kiro_crew.dashboard.handlers import work_ledger as ledger_routes

    chat = sb.chat_of(root)
    swarm_runtime.watch_ledger_of(chat)
    try:
        has = await asyncio.to_thread(ledger_routes.has_own_ledger, chat)
        if not has:
            return "no-ledger"
        # The patrol watches work items. With none open it would fire on its timer
        # for nothing: Conductor mode's watch ends only once items exist and close
        # (e2e v2, Grok N2). Runs wake the orchestrator at their end without it.
        open_items = await asyncio.to_thread(
            lambda: ledger_routes.list_own_items(chat, open_only=True)
        )
        if not open_items:
            return "no-open-item"
        outcome, reason = await conductor_patrol.ensure_patrol(
            state, chat, has_ledger=True, source=source
        )
    except Exception:  # noqa: BLE001 - the run already started or ended
        logger.warning("swarm: goal patrol not armed for %s", chat, exc_info=True)
        return "failed"
    return f"{outcome}:{reason}"


def budget_required_text(brief: sb.Brief) -> str:
    """Why a brief with no budget may not start while a ceiling is set, or ``""``."""
    try:
        ceiling = daily_ceiling(strict=True)
    except CeilingUnknown:
        ceiling = 1.0  # unknown counts as set: a budget is needed
    if brief.budget_credits is not None or ceiling <= 0:
        return ""
    return (
        "this run has no budget, and the chat has a daily credit ceiling "
        "(agent.swarm_daily_credit_ceiling): set budget_credits so the ceiling can hold it"
    )


async def dispatch_ceiling_refusal(
    state: Any, caller_key: str, *, marked: bool = True
) -> web.Response | None:
    """The ceiling check for a ``work_dispatch`` from a Swarm mode chat; ``None`` admits.

    Any other caller is admitted with no other work. *marked* is ``False`` for a plain
    create: it is admitted the same way, and is not recorded as a dispatch's item.
    """
    root = swarm_mode.swarm_root_of(state, caller_key)
    if root is None:
        return None
    key = str(getattr(root, "key", ""))
    held = _HELD_DISPATCHES.get()
    if not await _acquire_admission():
        why = _busy_text("this dispatch")
    else:
        keep = False
        try:
            why = await ceiling_refusal(
                key, None, what="this dispatch", state=state, rt=swarm_runtime.get()
            )
            # Admitted inside a request: the lock stays held until the request ends
            # (holding_dispatch_reservations), so the item is written before any
            # other admission checks. A direct call outside a request keeps nothing.
            keep = not why and held is not None
            if keep and held is not None:
                held.append((sb.chat_of(key), marked))
        finally:
            if not keep:
                admission_lock().release()
    swarm_mode.invalidate_daily(key)
    if not why:
        return None
    audit(key, "work_dispatch", "denied", "daily_ceiling")
    return _refuse("daily_ceiling", why, 409)


# ── the deny profiles a run needs ─────────────────────────────────────────


def deny_profile_refusal_for(agents: list[str]) -> str:
    """:func:`deny_profile_refusal` for named *agents*. Blocking."""
    return _deny_refusal(agents)


def deny_profile_refusal(brief: sb.Brief) -> str:
    """Why the installed deny profiles do not cover this run, or ``""``. Blocking.

    A run needs a governance profile bound to the member spec it opens and one bound
    to the swarm worker spec its orchestrator dispatches, and neither may still be
    the shipped example (``swarm_mode.DENY_PLACEHOLDERS``).
    """
    return _deny_refusal(
        [
            (
                swarm_mode.SWARM_MEMBER_OPEN_AGENT
                if brief.tools == sb.TOOLS_OPEN
                else swarm_mode.SWARM_MEMBER_READ_AGENT
            ),
            swarm_mode.SWARM_WORKER_AGENT,
        ]
    )


def _deny_refusal(agents: list[str]) -> str:
    from kiro_crew.platform import governance_profiles as gp

    missing: list[str] = []
    placeholder: list[str] = []
    try:
        gp.poll_profiles_fresh()
        snap = gp._store().snapshot()
        directory = gp._profiles_dir()
    except Exception:
        return "the governance profiles could not be read"
    for agent in agents:
        stem = snap.by_bind.get(("task", agent))
        if not stem:
            missing.append(agent)
            continue
        try:
            text = (directory / f"{stem}.json").read_text(encoding="utf-8")
        except OSError:
            missing.append(agent)
            continue
        if any(marker in text for marker in swarm_mode.DENY_PLACEHOLDERS):
            placeholder.append(f"{agent} ({stem}.json)")
    parts = []
    if missing:
        parts.append(f"no deny profile is bound to {', '.join(missing)}")
    if placeholder:
        parts.append(
            f"the deny profile for {', '.join(placeholder)} still holds the example values"
        )
    if not parts:
        return ""
    return (
        "; ".join(parts)
        + ". Install the swarm deny profiles with your own values in the data home's "
        "profiles folder (docs/guides/swarm-member-denies.md) before a swarm starts"
    )


def _workers(root: str) -> list[dict[str, Any]]:
    """The facilitator's worker items (its own work ledger), newest first.

    Read only; the ledger, dispatch and patrol are Conductor mode's, unchanged.
    """
    from kiro_crew.dashboard.handlers import work_ledger as ledger_routes

    try:
        items = ledger_routes.list_own_items(root)
    except Exception:
        logger.debug("swarm panel: no work ledger read for %s", root, exc_info=True)
        return []
    out = []
    for it in items:
        key = it.worker_session_key or ""
        try:
            spend = round(_usage_total(key), 4) if key else None
        except Exception:
            spend = None
        out.append(
            {
                "item_id": it.item_id,
                "title": it.title,
                "state": it.state,
                "status": it.status or "",
                "summary": it.summary,
                "session": key,
                "last_report_at": it.last_report_at,
                "spend": spend,
            }
        )
    out.sort(key=lambda r: str(r.get("last_report_at") or ""), reverse=True)
    return out


def _pick_run(root: str, raw: Any) -> str:
    """The board key a panel or facilitator call names (``run``), else the newest run."""
    runs = sb.run_numbers(root)
    if raw in (None, ""):
        return sb.board_key(root, runs[-1] if runs else 1)
    if isinstance(raw, bool) or not str(raw).isdigit() or int(raw) not in runs:
        raise sb.SwarmError("unknown_run", "this chat has no such run")
    return sb.board_key(root, int(raw))


def _live_run(root: str, raw: Any, what: str) -> str:
    """The run a facilitator call means: the named one, else the only live one."""
    if raw not in (None, ""):
        return _pick_run(root, raw)
    states = sb.run_states(root)
    live = [n for n, st in states.items() if st in sb.LIVE_STATES]
    if len(live) > 1:
        raise sb.SwarmError(
            "run_required",
            f"{len(live)} swarm runs are live ({', '.join(map(str, live))}); name one with "
            f"run=N to {what}",
        )
    if live:
        return sb.board_key(root, live[0])
    return _pick_run(root, None)


async def _note_decision(state: Any, key: str, line: str) -> None:
    """Append *line* to the chat's ``notes/decisions.md`` (best effort, never fails)."""
    from kiro_crew import swarm_files

    try:
        files = await asyncio.to_thread(_run_files_root, state, key)
        if files:
            await asyncio.to_thread(swarm_files.append_decision, files, line)
    except Exception:
        logger.debug("swarm: decision not noted for %s", key, exc_info=True)


def _lifts_by_itself(needed: float | None, budget: float | None, reserve: float) -> bool:
    """Whether a hold lifts with no raise: the runtime's own release rule, the stop
    line one reserve below the budget (``SwarmRuntime._maybe_release``), so the panel
    and the hold wake never promise a release the runtime does not make (e2e v7)."""
    return needed is not None and budget is not None and budget - needed >= reserve


def _shown_needed(needed: float | None, budget: float | None, reserve: float = 0.0) -> float | None:
    """The raise figure for Status: ``None`` when the hold lifts by itself
    (:func:`_self_release`)."""
    if _lifts_by_itself(needed, budget, reserve):
        return None
    return _raise_to(needed, budget)


def _self_release(
    needed: float | None, budget: float | None, reserve: float = 0.0
) -> dict[str, float] | None:
    """``{"needed", "budget"}`` when the hold needs no raise, else ``None``."""
    if needed is None or budget is None or not _lifts_by_itself(needed, budget, reserve):
        return None
    return {"needed": round(needed, 2), "budget": budget}


def _raise_to(needed: float | None, budget: float | None) -> float | None:
    """The smallest raise the panel names: the stop rule's figure, and always above
    the budget now set (a raise must exceed it)."""
    if needed is None:
        return None
    floor = swarm_runtime.raise_floor(needed)
    if budget is not None and floor <= budget:
        return swarm_runtime.raise_floor(budget)  # a raise must exceed the budget now set
    return floor


def _view(
    rt: swarm_runtime.SwarmRuntime,
    key: str,
    events: list[dict[str, Any]],
) -> dict[str, Any]:
    root = sb.chat_of(key)
    view = sb.board_view(events, rt.clock())
    runs = _runs(rt, root)
    view["runs"] = runs
    view["current_run"] = runs[-1]["run"] if runs else 1
    view["run"] = sb.run_of(key)
    view["max_live_runs"] = max_live_runs()
    view["max_member_cap"] = swarm_mode.max_member_cap()
    try:
        view["daily"] = {
            "spent": daily_spend(root, state=getattr(rt, "state", None)),
            "ceiling": daily_ceiling(),
            "reserved": round(live_reserve(rt, root), 4),
        }
    except Exception:
        logger.debug("swarm panel: daily spend not read for %s", root, exc_info=True)
    hold = rt.memory_holds.get(key)
    if hold is not None and view.get("state") in sb.LIVE_STATES:
        view["memory_hold"] = hold
    if rt.host_memory and float(rt.host_memory.get("free_gb", -1.0)) >= 0:
        # One admission for the whole gateway: every chat's member starts wait on it.
        view["host_memory"] = {**rt.host_memory, "held_runs": len(rt.memory_holds)}
    ledger = rt.budgets.get(key)
    names = {r["session"]: r["slot"] for r in view.get("slots", []) if r.get("session")}
    if ledger is not None:
        view["spend"] = {
            "settled": round(ledger.settled, 4),
            "in_flight": round(sum(ledger.in_flight.values()), 4),
            "reserve": round(ledger.reserve(), 4),
            "margin": round(ledger.margin, 4),
            "rate": round(ledger.rate, 4),
            "over": round(ledger.over, 4),
            "spend_rate": round(ledger.spend_rate(), 4),
            # The raise figure buys each member with work left one turn at the run
            # model's measured turn cost (e2e v8, Opus N27).
            "needed": (
                None
                if _lifts_by_itself(
                    rt.budget_needed(key, events), sb.budget_of(events), ledger.reserve()
                )
                else _raise_to(rt.release_figure(key, events), sb.budget_of(events))
            ),
            # Below the budget the run already has: the hold lifts by itself once the
            # stopped turns settle; never shown as a raise above the budget (v6 N22).
            "self_release": _self_release(
                rt.budget_needed(key, events), sb.budget_of(events), ledger.reserve()
            ),
            # A raise to ``needed`` releases the hold; this one also lets each live
            # member finish one turn at the run model's rate (e2e v3, Opus N9).
            "finish_turn": _finish_turn(rt, key, events, ledger),
            "running": sorted(ledger.in_flight),
            "by": {
                (sb.FACILITATOR if k == root else names.get(k, k)): round(v, 4)
                for k, v in ledger.settled_by.items()
            },
        }
    view["budget_changes"] = _budget_changes(events)
    live_state = getattr(rt, "state", None)
    root_slot = live_state.get_slot(root) if live_state is not None else None
    # The orchestrator's own model (the chat's pick), "" for the gateway default.
    view["orchestrator_model"] = str(getattr(root_slot, "model", "") or "")
    _notes_view(view, getattr(rt, "state", None), key)
    view["start_enabled"] = swarm_runtime.START_ENABLED and view["state"] == sb.STATE_PROPOSED
    rec = swarm_runtime.swarm_hold.record(key)
    view["hold"] = {
        "reasons": sorted((rec or {}).get("reasons") or {}),
        "owed": len((rec or {}).get("owed") or []),
    }
    waits = []
    for row in view.get("slots", []):
        row["dispatch_note"] = rt.dispatch_refusals.get((key, row["slot"]), "")
        wait = rt.approval_wait(row["session"]) if row.get("session") else None
        if wait is not None and view.get("state") in sb.LIVE_STATES:
            row["approval_wait"] = wait
            waits.append({"slot": row["slot"], "name": row.get("name") or row["slot"], **wait})
    # Members stalled on a person's approval card, oldest first (Status shows them).
    view["approval_waits"] = sorted(waits, key=lambda w: w["since"])
    started_under = str((sb.start_event(events) or {}).get("posture") or "")
    if view.get("files"):
        from kiro_crew import swarm_files

        # The chat's operator notes: run index, decisions, requests, permissions.
        view["operator_notes"] = str(swarm_files.notes_dir(view["files"]))
    live_state = getattr(rt, "state", None)
    if started_under and live_state is not None and view.get("state") in sb.LIVE_STATES:
        if not swarm_mode.autostart_posture(live_state, live_state.get_slot(root)):
            view["posture_lost"] = started_under
    workers = _workers(root)
    view["workers"] = workers
    # The chat total: every run's members once, the facilitator once over the whole
    # chat, every worker. Workers are outside every swarm's budget.
    member_total = 0.0
    estimated = 0.0
    for r in runs:
        by = None
        led = rt.budgets.get(sb.board_key(root, r["run"]))
        if led is not None:
            by = {k: v for k, v in led.settled_by.items() if k != root}
            member_total += sum(by.values()) + sum(v for k, v in led.in_flight.items() if k != root)
        else:
            final = (view if r["run"] == view["run"] else None) or {}
            spend = (final.get("spend") or {}) if final else None
            if spend is None or spend.get("by") is None:
                spend = _final_spend_event(sb.board_key(root, r["run"]))
            member_total += sum(
                float(v) for k, v in (spend.get("by") or {}).items() if k != sb.FACILITATOR
            )
            # Turns cut at a run end with no usage row, booked at their estimate (F1).
            estimated += float(spend.get("estimated") or 0.0)
    try:
        fac_total = _usage_total(root)
    except Exception:
        fac_total = 0.0
    worker_total = sum(w["spend"] or 0.0 for w in workers)
    view["chat_spend"] = {
        "members": round(member_total, 4),
        "facilitator": round(fac_total, 4),
        "workers": round(worker_total, 4),
        "total": round(member_total + fac_total + worker_total, 4),
    }
    if estimated:
        view["chat_spend"]["estimated"] = round(estimated, 4)
    return view


def _finish_turn(
    rt: swarm_runtime.SwarmRuntime,
    key: str,
    events: list[dict[str, Any]],
    ledger: Any,
) -> float | None:
    """The raise that releases the hold and pays one more turn of each live member:
    ``needed`` plus one turn per bound member at the run's rate, the turn as long as
    the run model's learned member turn (:func:`swarm_runtime.model_turn_secs`; 60 s
    before any settles; e2e v4, Opus N14)."""
    # From the panel's own release figure (measured turn cost, e2e v8 Opus N27).
    needed = rt.release_figure(key, events)
    if needed is None:
        return None
    members = len(sb.member_sessions(events))
    turn = swarm_runtime.model_turn_secs(ledger.model)
    extra = members * ledger.spend_rate() * turn
    return _raise_to(needed + extra, sb.budget_of(events))


def _utc(at: Any) -> str:
    """*at* (epoch seconds) as ``2026-12-21T06:53:18Z``; ``""`` when not a time."""
    if not isinstance(at, (int, float)) or isinstance(at, bool):
        return ""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(at)))


def _budget_changes(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each raise of the run's budget, oldest first: old, new, who, when (GPT F11)."""
    brief = sb.brief_of(events) or {}
    current = brief.get("budget_credits")
    out: list[dict[str, Any]] = []
    for ev in events:
        if ev.get("kind") == "budget_raised" and isinstance(ev.get("to"), (int, float)):
            out.append(
                {
                    "from": current,
                    "to": ev["to"],
                    "who": ev.get("who") or "person",
                    "at": ev.get("at"),
                    # The time to quote: ISO UTC, never the raw epoch (e2e v10, N36).
                    "at_utc": _utc(ev.get("at")),
                }
            )
            current = ev["to"]
    return out


def _final_spend_event(key: str) -> dict[str, Any]:
    """An ended run's last final ``spend`` event from its board, ``{}`` when none."""
    try:
        events = sb.read_events(key)
    except sb.SwarmError:
        return {}
    for ev in reversed(events):
        if ev.get("kind") == "spend" and ev.get("final"):
            return ev
    return {}


def _final_by(key: str) -> dict[str, float]:
    """An ended run's final per-agent spend from its board, ``{}`` when none."""
    return {k: float(v) for k, v in (_final_spend_event(key).get("by") or {}).items()}


# ── MCP routes ────────────────────────────────────────────────────────────


async def _formula_fields(brief: sb.Brief) -> dict[str, Any]:
    """``budget_credits`` and ``budget_basis`` from the formula, for a brief with no
    budget (``swarm_sizing.formula_budget``, never below the start floor)."""
    from kiro_crew import swarm_sizing

    def _formula() -> tuple[float, str]:
        models = [
            swarm_runtime._resolve_model(brief.model_for(f"m{i}"))
            for i in range(1, brief.members_at_start + 1)
        ]
        for m in dict.fromkeys(models):
            swarm_runtime.seed_model_turns(m)
        run_model = swarm_runtime._resolve_model(brief.model)
        floor = swarm_runtime.smallest_budget(
            brief, 0.0, swarm_runtime.model_rate(run_model), run_model
        )
        return swarm_sizing.formula_budget(
            models, brief.time_limit_min, swarm_runtime.member_minute_rate, floor
        )

    budget, working = await asyncio.to_thread(_formula)
    return {"budget_credits": budget, "budget_basis": f"formula: {working}"}


async def _sized_brief(
    slot: Any, brief: sb.Brief, rt: swarm_runtime.SwarmRuntime
) -> sb.Brief | web.Response:
    """*brief* with its model and budget admitted by source (owner ruling R1).

    A model the brief names must be one the person named in this chat (or the
    gateway default), and a budget a number the person gave; otherwise refused, so
    a value taken from memory never starts a run, auto-start included. With no
    budget, Kiro Crew sets the formula's (``swarm_sizing.formula_budget``) and writes
    its working into the brief.
    """
    from kiro_crew import swarm_sizing
    from kiro_crew.history_schema import HUMAN_TURN_META_KEY

    texts = swarm_sizing.person_texts(
        list(getattr(slot, "messages", []) or []), HUMAN_TURN_META_KEY
    )
    default = await asyncio.to_thread(swarm_runtime._resolve_model, "")
    for model in brief.models():
        if model != default and not swarm_sizing.named_by_person(model, texts):
            return _refuse(
                "model_not_named",
                f"model {model} was not named by the person in this chat. A run's model is "
                "the person's choice, never one from memory or an earlier chat: omit model "
                "(the gateway default"
                + (f", {default}" if default else "")
                + ") or ask the person which model to use.",
                409,
            )
    source = (
        "named by the person"
        if any(m and m != default for m in brief.models())
        else "the gateway default"
    )
    update: dict[str, Any] = {"model_source": source}
    if brief.budget_credits is not None:
        if not swarm_sizing.budget_named_by_person(brief.budget_credits, texts):
            return _refuse(
                "budget_not_named",
                f"a budget of {brief.budget_credits:g} credits was not given by the person in "
                "this chat. A run's budget is the person's number, never one from memory: "
                "omit budget_credits and Kiro Crew sets it from members x credits per "
                "member-minute x minutes x 0.5, with the working shown in the brief.",
                409,
            )
        update["budget_basis"] = "named by the person"
    else:
        update.update(await _formula_fields(brief))
    return brief.model_copy(update=update)


#: Where the orchestrator's own read mark is kept in a run's ``reads.json``.
FACILITATOR_MARK: Final[str] = sb.FACILITATOR
#: The lists a status reply gives up first when it is too long, oldest entries
#: first; proposals, checks and asks go last and are returned newest first.
_STATUS_FIT_ORDER: Final[list[str]] = [
    "threads",
    "findings",
    "notes",
    "cite_reads",
    "refusals",
    "recruits",
    "budget_changes",
    "closed_requests",
    "runs",
    # ``members`` and ``checkers`` repeat ``slots``: they go before anything unique.
    "members",
    "checkers",
    "changes",
    "slots",
    "asks",
    "checks",
    "proposals",
]


async def _fitted_status(
    root: str, view: dict[str, Any], events: list[dict[str, Any]], body: dict[str, Any]
) -> dict[str, Any]:
    """``swarm_status`` as valid JSON under :data:`sbv.READ_REPLY_CHARS` (handoff Q5).

    The changes since the orchestrator's own last status read (its mark in
    ``reads.json``, advanced by this read) come first; proposals, checks and asks are
    newest first and the last to lose entries; threads and findings give way first,
    and ``trimmed`` names what was left out. ``section=`` returns one section.
    """
    section = str(body.get("section") or "").strip()
    since = body.get("since")
    since_seq = int(since) if isinstance(since, int) and not isinstance(since, bool) else 0
    view = {k: v for k, v in view.items() if k != "brief_lines"}
    view["board"] = sbv.board_paths(events)
    if section:
        items = sbv.section_items(view, section, since_seq)
        out = board_log.fit(
            {
                "run": view.get("run"),
                "state": view.get("state"),
                "section": section,
                "since": since_seq,
                "items": items,
                "board": view["board"],
            },
            sbv.READ_REPLY_CHARS,
            ["items"],
        )
        return out
    upto = await asyncio.to_thread(sb.read_mark, root, FACILITATOR_MARK)
    changes, left_out = sbv.changes_since(events, upto)
    newest = int(events[-1]["seq"]) if events else 0
    try:
        await asyncio.to_thread(sb.mark_read, root, FACILITATOR_MARK, newest)
    except (OSError, sb.SwarmError):
        logger.debug("swarm: the orchestrator's read mark for %s not kept", root, exc_info=True)
    view["changes"] = changes
    if left_out:
        view["changes_left_out"] = left_out
    view["read_mark"] = {"from": upto, "to": newest}
    for run in view.get("runs") or []:
        if isinstance(run.get("objective"), str) and len(run["objective"]) > 200:
            run["objective"] = run["objective"][:200] + "..."
    out = board_log.fit(view, sbv.READ_REPLY_CHARS, _STATUS_FIT_ORDER)
    for key in ("proposals", "checks", "asks"):
        if isinstance(out.get(key), list):
            out[key] = out[key][::-1]
    out["order"] = "proposals, checks and asks are newest first"
    if out.get("trimmed"):
        out["next"] = (
            "older entries were left out to keep this reply whole; read them with "
            "section=<name> since=N or from the board log"
        )
    return out


async def api_swarm_facilitator(request: web.Request) -> web.Response:
    """POST /api/swarm/facilitator -- the facilitator's start (record), status, stop."""
    from kiro_crew.dashboard.handlers.work_ledger import _caller_key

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
            run = body.pop("run", None)
            reason = str(body.pop("reason", "") or "").strip()
            step_id = str(body.pop("step", "") or "").strip()
            set_by_crew = sorted(sb.BRIEF_SOURCE_FIELDS & set(body))
            if set_by_crew:
                return _refuse(
                    "invalid_value", f"{', '.join(set_by_crew)} is written by Kiro Crew", 400
                )
            brief = sb.parse_brief(body)
            step_refused = await plan_start_refusal(state, root, step_id)
            if step_refused:
                audit(root, "brief", "denied", "plan_step")
                return _refuse("plan_step_waits", step_refused, 409)
            over = swarm_mode.member_cap_refusal(brief.member_cap)
            if over:
                audit(root, "brief", "denied", "member_cap")
                return _refuse("invalid_value", over, 400)
            bad_model = await _model_refusal(request, slot, brief)
            if bad_model is not None:
                audit(root, "brief", "denied", "model_unavailable")
                return bad_model
            bad_input = await asyncio.to_thread(inputs_refusal, brief)
            if bad_input:
                audit(root, "brief", "denied", "input_hidden")
                return _refuse("input_refused", bad_input, 409)
            # The model's and the budget's source (owner ruling R1), before anything is
            # recorded: one rule for a proposed brief and an auto-start alike.
            sized = await _sized_brief(slot, brief, rt)
            if isinstance(sized, web.Response):
                audit(root, "brief", "denied", "sizing_source")
                return sized
            brief = sized
            async with admission() as admitted:  # a check only: a brief commits nothing
                why = (
                    await ceiling_refusal(
                        root,
                        float(brief.budget_credits or 0.0),
                        what="swarm_start",
                        state=state,
                        rt=rt,
                    )
                    if admitted
                    else _busy_text("swarm_start")
                )
            if why:
                audit(root, "brief", "denied", "daily_ceiling")
                return _refuse("daily_ceiling", why, 409)
            if brief.budget_credits is not None:
                # The floor Start applies (one function, the same rate), said now, so
                # the brief is fixed before the person presses Start.
                too_small = await start_floor_refusal(brief, rt)
                if too_small:
                    audit(root, "brief", "denied", "budget_too_small")
                    return _refuse(
                        "budget_too_small",
                        too_small + " Raise budget_credits, or start fewer members.",
                        409,
                    )
            if swarm_mode.autostart_posture(state, slot) and budget_required_text(brief):
                # Under YOLO or Trust all the brief would start at once: refused, so the
                # orchestrator sends it again with a budget.
                audit(root, "brief", "denied", "budget_required")
                return _refuse("budget_required", budget_required_text(brief), 409)
            written = await asyncio.to_thread(
                sb.record_brief, root, brief, run=run, cap=max_live_runs()
            )
            key = str(written["board"])
            rt.track(key)
            audit(key, "brief", "ok", f"style={brief.style}")
            await reopen_goal(state, rt, root)
            if step_id:
                await bind_plan_run(state, rt, root, step_id, int(written["run"]))
            await _note_decision(
                state,
                key,
                f"run {written['run']} {brief.name or '(unnamed)'}: model "
                f"{brief.model or 'default'}"
                + (f" (roster {', '.join(brief.member_models)})" if brief.member_models else "")
                + f", {brief.members_at_start} members at start, cap {brief.member_cap}, "
                f"budget {brief.budget_credits if brief.budget_credits is not None else 'none'}, "
                f"{brief.time_limit_min} min, tools {brief.tools}, style {brief.style}; "
                f"reason: {reason or 'not given'}",
            )
            await arm_goal_patrol(state, key, "swarm-start")
            auto = swarm_mode.autostart_posture(state, slot)
            held_back = ""
            if auto and not brief.name:
                held_back = "it has no name (YOLO and Trust all start only a named run)"
            elif auto and daily_ceiling() <= 0:
                held_back = "the daily credit ceiling is off (agent.swarm_daily_credit_ceiling)"
            if held_back:
                audit(key, "auto_start", "denied", "needs_name_or_ceiling")
                auto = ""
            if auto:
                # Under YOLO or Trust all the brief starts at once: no Start press.
                refused = await _start_gates(state, root, "auto_start")
                if refused is None:
                    refused = await _start_run(state, rt, key, auto=auto)
                if refused is not None:
                    return refused
                return _json(
                    {
                        "ok": True,
                        "run": written["run"],
                        "state": sb.run_state(await rt.events(key)),
                        "auto_started": auto,
                        "brief": brief.text_lines(),
                        "next": f"Run {written['run']} started at once ({auto}: no Start "
                        "press). Tell the person; keep chasing the goal with more swarms or "
                        "workers as fits, within the caps, and report results.",
                    }
                )
            return _json(
                {
                    "ok": True,
                    "run": written["run"],
                    "state": sb.STATE_PROPOSED,
                    "brief": brief.text_lines(),
                    "next": (f"Not started at once: {held_back}. " if held_back else "")
                    + f"Nothing runs yet. Ask the person to check run {written['run']}'s "
                    "brief on the Swarm panel and press Start.",
                }
            )
        if op == "status":
            note = body.get("note")
            decision = str(body.get("decision") or "").strip()
            chat = root
            plan = str(body.get("plan") or "").strip()
            if plan:
                await _keep_plan(state, rt, chat, plan)
            if body.get("steps") is not None or body.get("step") is not None:
                planned = await _keep_steps(state, rt, chat, body.get("steps"), body.get("step"))
                if planned:
                    return _refuse("invalid_plan", planned, 400)
            closing = str(body.get("close_goal") or "").strip()
            if closing:
                closed = await close_goal(state, rt, chat, closing[:480])
                # Its own close: once its turn settles and the line is written, it is
                # woken once with the figure (internal ac4bbd4, F2).
                rt.note_own_goal_close(sb.chat_of(chat))
                if closed.get("refused"):
                    return _refuse("goal_close_incomplete", str(closed["refused"]), 409)
            wanted = str(body.get("orchestrator_model") or "").strip()
            if wanted:
                refused = await _set_orchestrator_model(state, chat, wanted)
                if refused is not None:
                    return refused
            root = _live_run(root, body.get("run"), "post a note")
            if not await rt.events(root):
                # A chat with no swarm run yet (a worker-only goal): its plan, goal
                # and spend, never "not started" (internal b62cbe3, F3).
                if note:
                    return _refuse("not_started", "a note needs a swarm run; call swarm_start", 404)
                full = await asyncio.to_thread(_view, rt, root, [])
                if decision:
                    await _note_decision(
                        state,
                        chat,
                        f"{decision} [{_chat_total_text(full.get('chat_spend') or {})}]",
                    )
                return _json(
                    {
                        "ok": True,
                        "exists": False,
                        "state": "",
                        **(await _folders(state, root, run=False)),
                        "next": "No swarm run in this chat yet; the goal's plan steps, "
                        "goal state, requests, workers and chat spend are below.",
                        **{
                            k: full.get(k)
                            for k in (
                                "runs",
                                "goal",
                                "plan",
                                "plan_steps",
                                "requests",
                                "closed_requests",
                                "workers",
                                "chat_spend",
                            )
                        },
                    }
                )
            cite_read = body.get("cite_read")
            if cite_read is not None:
                # The orchestrator's own read of a proposal's cited lines (e2e v8, M4).
                if not isinstance(cite_read, dict):
                    return _refuse("invalid_value", "cite_read is {proposal, path, lines}", 400)
                read_ev = sb.member_event("cite_read", cite_read)
                read_ev["who"] = sb.FACILITATOR
                read, events = await rt.call(
                    root,
                    sb.append,
                    read_ev,
                    check=lambda ev: sb._require_writable(ev, rt.clock()) and None,
                )
                if read:
                    await rt.after_write(root, read[-1], events)
            if note:
                noted, events = await rt.call(
                    root,
                    sb.append,
                    {
                        "kind": "note",
                        "who": sb.FACILITATOR,
                        "text": sb._text(note, "note", sb.MAX_TEXT_CHARS),
                    },
                    check=lambda ev: sb._require_writable(ev, rt.clock()) and None,
                )
                if noted:
                    await rt.after_write(root, noted[-1], events)
            events = await rt.events(root)
            if not events:
                return _refuse("not_started", "no brief yet; call swarm_start", 404)
            view = sb.board_view(events, rt.clock())
            view["run"] = sb.run_of(root)
            if root in rt.memory_holds and view.get("state") in sb.LIVE_STATES:
                view["memory_hold"] = rt.memory_holds[root]
            if view.get("files"):
                from kiro_crew import swarm_files

                view["operator_notes"] = str(swarm_files.notes_dir(view["files"]))
            view["runs"] = [
                {k: r.get(k) for k in ("run", "name", "state", "objective", "outcome", "spend")}
                for r in _runs(rt, sb.chat_of(root))
            ]
            # The one booking rule (e2e v3): a run's spend is its members'; the
            # orchestrator is booked to the chat. A goal's total is this chat total.
            full = _view(rt, root, events)
            chat_spend = full.get("chat_spend") or {}
            view["chat_spend"] = chat_spend
            # The person's raises, so the orchestrator reports them (e2e v4, Opus N15),
            # and what the goal still waits on from a person.
            view["budget_changes"] = full.get("budget_changes") or []
            # Each member's open approval card (since, tool), so an unanswered card
            # is named as the cause (e2e v6, Opus N23).
            view["approval_waits"] = full.get("approval_waits") or []
            view["requests"] = full.get("requests") or []
            view["closed_requests"] = full.get("closed_requests") or []
            view["plan_steps"] = full.get("plan_steps") or []
            view.update(await _folders(state, root, run=True))
            if decision:
                await _note_decision(state, chat, f"{decision} [{_chat_total_text(chat_spend)}]")
            return _json(await _fitted_status(root, view, events, body))
        if op == "request":
            return await _facilitator_request(state, rt, root, body)
        if op == "stop":
            root = _live_run(root, body.get("run"), "stop")
            reason = str(body.get("reason") or "stopped by the facilitator")[:480]
            done = await rt.finish(root, sb.STATE_STOPPED, reason, who=sb.FACILITATOR)
            return _json({"ok": True, "run": sb.run_of(root), "stopped": done})
    except sb.SwarmError as exc:
        audit(root, f"facilitator_{op}", "denied", exc.code)
        return _swarm_error(exc)
    return _refuse("invalid_value", "op must be start, status or stop")


async def _member_read(
    rt: swarm_runtime.SwarmRuntime,
    root: str,
    sid: str,
    row: dict[str, Any],
    body: dict[str, Any],
) -> dict[str, Any]:
    """A member's ``swarm_read`` (:func:`sbv.member_view`); a plain read advances the
    member's read mark, a ``section=`` read does not."""
    events = await rt.events(root)
    section = str(body.get("section") or "").strip()
    since = body.get("since")
    since_seq = int(since) if isinstance(since, int) and not isinstance(since, bool) else 0
    upto = await asyncio.to_thread(sb.read_mark, root, sid)
    view = await asyncio.to_thread(
        sbv.member_view, events, sid, upto, rt.clock(), section=section, since=since_seq
    )
    if not section:
        newest = int(events[-1]["seq"]) if events else 0
        try:
            await asyncio.to_thread(sb.mark_read, root, sid, newest)
        except (OSError, sb.SwarmError):
            logger.debug("swarm: read mark for %s not kept", sid, exc_info=True)
    return view


#: Rollback lever for the attested-caller rule below, read per request: set
#: ``KIROCREW_SWARM_MEMBER_ATTEST=0`` in the gateway's environment to admit an
#: unattested member call again (the board then trusts the declared key, as before).
MEMBER_ATTEST_ENV: Final[str] = "KIROCREW_SWARM_MEMBER_ATTEST"


def member_caller_attested(request: web.Request) -> bool:
    """Whether the member call's declared session is attested, not only declared.

    Over the unix socket the kernel peer check must have verified the declared key
    as the peer process's own session (``peer_verified``); over TCP loopback a
    verified ``X-Session-Token`` must bind it (``unattested_session_key`` False); and
    a call from a pooled board server (one gatewayd backend serving every member's
    stub) carries the calling member's signed per-session token in its caller block,
    which must verify to the declared key (``session_key_is_attested``). Without the
    last arm only the member whose stub spawned its own backend was attested (B2,
    smoke on a256c83). A peer with none of these is refused, where other internal
    routes still admit it. Blocking on the token arm (a file read): call it off the
    event loop.
    """
    import os

    from kiro_crew.session_token_sig import verify_session_token

    if os.environ.get(MEMBER_ATTEST_ENV, "1") == "0":
        return True
    if request.get("peer_verified") is True or request.get("unattested_session_key") is False:
        return True
    declared = request.headers.get("X-Session-Key", "")
    token = request.headers.get("X-Session-Token", "")
    if not isinstance(declared, str) or not isinstance(token, str) or not token:
        return False
    declared = declared.strip().removeprefix("dashboard:")
    # The token is minted for the provider's key; the fold is the lossless
    # ``dashboard:`` strip ``_caller_key`` applies, so both spellings of one session match.
    attested = verify_session_token(token).removeprefix("dashboard:")
    return bool(declared) and attested == declared


async def api_swarm_member(request: web.Request) -> web.Response:
    """POST /api/swarm/member -- a member's (or checker's) read and post."""
    from kiro_crew.dashboard.handlers.work_ledger import _caller_key

    refused = _preview_refusal()
    if refused is not None:
        return refused
    key, refusal = await _caller_key(request, "swarm_member")
    if refusal is not None:
        return refusal
    assert key is not None
    if not await asyncio.to_thread(member_caller_attested, request):
        # Kiro Crew is the board's only writer, and it stamps each event with the
        # caller's identity: a key only the caller's own word vouches for is refused,
        # so a member's shell cannot post as another member (review: Opus M2).
        audit(key, "member_call", "denied", "caller_unattested")
        return _refuse(
            "caller_unattested",
            "this call's session is not attested by the kernel peer check or a verified "
            "session token, so the swarm board does not take it",
            403,
        )
    state = request.app["state"]
    rt = _runtime(request)
    slot = state.get_slot(key)
    if getattr(slot, "agent", "") == swarm_mode.SWARM_POSTER_AGENT:
        return await _poster_call(request, state, slot)
    skey = getattr(slot, "key", key)
    root = rt.root_of_member(skey) or rt.root_of_member(key)
    if not root:
        # Not in the live index: look the board up from disk (a just-dispatched member).
        # The runtime's tracked boards first (boot reindexes every live one), then
        # the rest on disk: only a member the index has not seen yet gets this far.
        tracked = sorted(rt._roots)
        for r in tracked + [k for k in sb.list_board_keys() if k not in rt._roots]:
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
    name = body.pop("name", None)
    try:
        events = await rt.events(root)
        mine = sb.slot_for_session(events, skey)
        if mine is not None and mine["role"] == sb.ROLE_MEMBER and not mine.get("name"):
            # A member names itself on its first read; nothing else is admitted first.
            if op != "read" or name is None:
                raise sb.SwarmError(
                    "name_required",
                    "pick your name first: call swarm_read with name=<your name> (2-20 "
                    "characters: lower-case letters, digits and single dashes, a letter first; "
                    "unique in this run; not person, facilitator or another member's name)",
                )
            chosen = await rt.call(root, sb.name_member, skey, name)
            audit(root, "member_named", "ok", f"{mine['slot']} as {chosen}")
            await rt.rename_member_chat(root, skey, chosen)
        elif name is not None and mine is not None and name != mine.get("name"):
            raise sb.SwarmError(
                "name_set", f"you are already named {mine.get('name')}; a name cannot change"
            )
        row = await rt.call(root, sb.join, skey)
        sid = row["slot"]
        if op == "read":
            return _json(await _member_read(rt, root, sid, row, body))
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
                    "you": sb.names_of(events).get(sid) or sid,
                    "seq": written.get("seq"),
                    **{k: written[k] for k in ("version", "proposal") if k in written},
                    **extra,
                }
            )
    except sb.SwarmError as exc:
        audit(root, f"member_{op or 'call'}", "denied", f"{exc.code}")
        try:
            # A refused read is not audited on the board: it would fill the event cap.
            if exc.code not in ("not_a_swarm", "board_corrupt", "board_full") and op != "read":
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


async def _panel_run(
    request: web.Request, chat: str, *, with_body: bool = True
) -> tuple[str, dict[str, Any], web.Response | None]:
    """``(board key, body, refusal)`` for a panel action on the run it names.

    The run is ``run`` in the body or the query; with none, the chat's newest run.
    """
    body: dict[str, Any] = {}
    if with_body:
        try:
            got = await request.json()
        except Exception:
            if request.can_read_body:
                return "", {}, _refuse("invalid_json", "the body must be a JSON object")
            got = {}
        if not isinstance(got, dict):
            return "", {}, _refuse("invalid_json", "the body must be a JSON object")
        body = dict(got)
    try:
        key = _pick_run(chat, body.pop("run", None) or request.query.get("run"))
    except sb.SwarmError as exc:
        return "", body, _refuse(exc.code, exc.message, 404)
    return key, body, None


async def api_chat_swarm(request: web.Request) -> web.Response:
    """GET /api/chat/slots/{slot}/swarm -- the board of Swarm mode chat *slot*."""
    root, refused = await _panel_gate(request, "swarm.read")
    if refused is not None:
        return refused
    rt = _runtime(request)
    key, _, bad = await _panel_run(request, root, with_body=False)
    if bad is not None:
        return bad
    try:
        events = await rt.events(key)
    except sb.BoardCorrupt as exc:
        return _json({"exists": True, "state": "board_corrupt", "error": exc.message})
    if events:
        rt.track(key)
    view = await asyncio.to_thread(_view, rt, key, events)
    if not view.get("exists") and view.get("runs"):
        view["exists"] = True  # a run opened and waits for its brief
        view["state"] = ""
    if not view.get("exists") and view.get("workers"):
        view["exists"] = True  # workers only, no swarm yet
        view["state"] = ""
    return _json(view)


async def start_floor_refusal(brief: sb.Brief, rt: swarm_runtime.SwarmRuntime) -> str:
    """Why *brief*'s budget cannot start a run, or ``""``: the ONE floor ``swarm_start``
    and Start both apply (:func:`swarm_runtime.smallest_budget` at the run model's
    :func:`swarm_runtime.model_rate`). The run's budget is its members' alone, so no
    orchestrator allowance is in it (e2e v3: the two checks used different
    allowances and disagreed, 10 against 10.03)."""
    if brief.budget_credits is None:
        return ""
    rate = await asyncio.to_thread(swarm_runtime.model_rate_prior, brief.model, rt.clock())
    model = await asyncio.to_thread(swarm_runtime._resolve_model, brief.model)
    floor = swarm_runtime.smallest_budget(brief, 0.0, rate, model)
    if brief.budget_credits >= floor:
        return ""
    return (
        f"a budget of {brief.budget_credits:g} credits is held before a first member turn "
        f"can finish: the reserve for each of the {brief.members_at_start} members at start "
        f"and one member turn at about {rate:.3g} credits a second come to {floor:g}. Set "
        f"the budget to at least {floor:g} now (the rate is learned as member turns settle, "
        "so the figure can move)."
    )


async def _start_gates(state: Any, chat: str, operation: str) -> web.Response | None:
    """The refusals every Start passes, the person's and an auto-start alike."""
    if not swarm_runtime.START_ENABLED:
        audit(chat, operation, "denied", "start_not_enabled")
        return _refuse(
            "start_not_enabled", "Start is not enabled in this build step (rfc 5.10a)", 409
        )
    from kiro_crew.dashboard import session_control as sc

    await sc.prewarm_enabled_check()
    if not sc.session_control_enabled():
        audit(chat, operation, "denied", "session_control_disabled")
        return _refuse(
            "session_control_disabled",
            "Swarm mode needs Settings > Agent > Session control (agent.session_control) on",
            409,
        )
    why = swarm_runtime.backend_refusal(state, state.get_slot(chat))
    if why:
        audit(chat, operation, "denied", "backend")
        return _refuse("backend_not_accepted", why, 409)
    why = await asyncio.to_thread(member_sandbox_refusal)
    if why:
        audit(chat, operation, "denied", "sandbox_required")
        return _refuse("sandbox_required", why, 409)
    return None


def member_sandbox_refusal() -> str:
    """Why this host cannot run swarm members, or ``""`` (handoff D3).

    Every member runs with its home folder and data home hidden; a host whose sandbox
    tier or backend cannot hide them would refuse each member's spawn, so Start is
    refused up front with the reason. Blocking.
    """
    from kiro_crew.sandbox import credential_mask_applies
    from kiro_crew.sandbox_tiers import configured_sandbox_mode

    try:
        mode = configured_sandbox_mode()
        applies = credential_mask_applies(mode)
    except Exception:
        return "the sandbox could not be checked, so no member could be started hidden"
    if applies:
        return ""
    return (
        "swarm members run with the home folder and data home hidden, and this host's "
        f"sandbox (agent.sandbox: {mode}) cannot hide folders: turn the sandbox on, or run "
        "the swarm on a host whose sandbox works"
    )


def inputs_refusal(brief: sb.Brief, files: str = "") -> str:
    """The first of *brief*'s inputs members may not read, as a refusal, or ``""``."""
    from kiro_crew import swarm_sandbox

    for path in brief.inputs:
        why = swarm_sandbox.input_refusal(path, files)
        if why:
            return why
    return ""


def _run_files_root(state: Any, key: str) -> str:
    """Where run *key*'s folders go: the facilitator chat's workspace (``swarm_files``)."""
    from kiro_crew import swarm_files

    chat = sb.chat_of(key)
    slot = state.get_slot(chat)
    base = swarm_files.workspace_base(getattr(slot, "workspace", "") or None)
    if base is None:
        return ""
    return str(swarm_files.run_root(base, chat, sb.run_of(key)))


def _member_spec_for(brief: sb.Brief) -> tuple[dict[str, Any], str]:
    """``(start fields, refusal)``: the member spec a run opens and the servers it carries.

    An open run with a ``servers`` list gets its own member spec carrying only those
    (and a copy of the open member's deny profile); a name the person does not have
    is refused. Blocking.
    """
    from kiro_crew.agent_materialization import swarm_agents

    if brief.tools != sb.TOOLS_OPEN:
        extra: dict[str, Any] = {"servers": [], "servers_scope": "none (read-only run)"}
        if not brief.block_aws:
            return extra, ""
        try:
            agent = swarm_agents.install_run_member_spec((), open_tools=False, block_aws=True)
        except (OSError, ValueError) as exc:
            return {}, f"the run's member spec could not be written: {exc}"
        why = deny_profile_refusal_for([agent])
        return ({**extra, "member_agent": agent}, "") if not why else ({}, why)
    have = swarm_agents.person_server_names()
    unknown = [s for s in brief.servers if s not in have]
    if unknown:
        return {}, (
            f"servers names {', '.join(unknown)}, which the person's merged agent spec does "
            f"not have (it has: {', '.join(have) or 'none'})"
        )
    if not brief.servers and not brief.block_aws:
        # An empty list means every configured server: say so where it is recorded,
        # so it is not read as "none" (e2e v4, GPT m1).
        return {"servers": have, "servers_scope": f"all configured servers ({len(have)})"}, ""
    try:
        agent = swarm_agents.install_run_member_spec(brief.servers, block_aws=brief.block_aws)
    except (OSError, ValueError) as exc:
        return {}, f"the run's member spec could not be written: {exc}"
    why = deny_profile_refusal_for([agent])
    if why:
        return {}, why
    if not brief.servers:
        return {
            "servers": have,
            "servers_scope": f"all configured servers ({len(have)})",
            "member_agent": agent,
        }, ""
    return {
        "servers": list(brief.servers),
        "servers_scope": f"named in the brief ({len(brief.servers)})",
        "member_agent": agent,
    }, ""


async def _start_run(
    state: Any, rt: swarm_runtime.SwarmRuntime, key: str, *, auto: str = ""
) -> web.Response | None:
    """Move run *key* from proposed to running (budget floor, cap, folders); ``None`` on success.

    *auto* names the posture that started it without a press (``yolo`` / ``trust``).
    """
    brief = sb.parse_brief(sb.brief_of(await rt.events(key)) or {})
    too_small = await start_floor_refusal(brief, rt)
    if too_small:
        audit(key, "auto_start" if auto else "start", "denied", "budget_too_small")
        return _refuse("budget_too_small", too_small, 409)
    why = await asyncio.to_thread(deny_profile_refusal, brief)
    if why:
        audit(key, "auto_start" if auto else "start", "denied", "deny_profiles")
        return _refuse("deny_profiles", why, 409)
    why = budget_required_text(brief)
    if why:
        audit(key, "auto_start" if auto else "start", "denied", "budget_required")
        return _refuse("budget_required", why, 409)
    # The run's member spec and folders are made first: no profile or file work
    # holds the gateway's admission lock.
    extra, bad = await asyncio.to_thread(_member_spec_for, brief)
    if bad:
        audit(key, "auto_start" if auto else "start", "denied", "servers")
        return _refuse("unknown_server", bad, 409)
    files = await asyncio.to_thread(_run_files_root, state, key)
    bad_input = await asyncio.to_thread(inputs_refusal, brief, files)
    if bad_input:
        audit(key, "auto_start" if auto else "start", "denied", "input_hidden")
        return _refuse("input_refused", bad_input, 409)
    # One admission at a time on the gateway: the ceiling check and the start append
    # are one step, so no Start, auto-start or dispatch passes against the same spend.
    async with admission() as admitted:
        why = (
            await ceiling_refusal(
                key,
                float(brief.budget_credits or 0.0),
                what="Start",
                state=state,
                rt=rt,
                exclude=key,
            )
            if admitted
            else _busy_text("Start")
        )
        if why:
            audit(key, "auto_start" if auto else "start", "denied", "daily_ceiling")
            return _refuse("daily_ceiling", why, 409)
        # The approval posture the run starts under, kept on the start event: after
        # a restart the chat gets Trust back for a live run, and the panel says when
        # the chat no longer holds what the run started under.
        posture = auto or swarm_mode.autostart_posture(state, state.get_slot(sb.chat_of(key)))
        async with rt.lock(key):
            await rt.call(
                key,
                sb.start,
                allowance=0.0,  # the orchestrator is booked to the chat, not the run
                now=rt.clock(),
                cap=max_live_runs(),
                files=files or None,
                auto=auto,
                extra={**extra, **({"posture": posture} if posture else {})},
            )
    swarm_mode.invalidate_daily(key)
    rt.track(key)
    await arm_goal_patrol(state, key, "swarm-run-started")
    if auto:
        audit(key, "auto_start", "ok", f"started without a Start press under {auto}")
    else:
        audit(key, "start", "ok", "person pressed Start")
    await rt.tick_root(key)
    return None


async def api_chat_swarm_start(request: web.Request) -> web.Response:
    """POST .../swarm/start -- the person's Start (optionally with an edited brief)."""
    root, refused = await _panel_gate(request, "swarm.start")
    if refused is not None:
        return refused
    state = request.app["state"]
    refused = await _start_gates(state, root, "start")
    if refused is not None:
        return refused
    root, body, bad = await _panel_run(request, root)
    if bad is not None:
        return bad
    rt = _runtime(request)
    try:
        if isinstance(body.get("brief"), dict):
            events = await rt.events(root)
            if sb.run_state(events) != sb.STATE_PROPOSED:
                raise sb.SwarmError("not_proposed", "no brief waits for Start")
            stored = sb.brief_of(events) or {}
            before = stored.get("budget_credits")
            change = {
                k: v for k, v in dict(body["brief"]).items() if k not in sb.BRIEF_SOURCE_FIELDS
            }
            merged = {**stored, **change}
            # The person's own edit on the panel is the person's choice (R1).
            if "budget_credits" in change and change["budget_credits"] != before:
                merged["budget_basis"] = "set by the person on the Swarm panel"
            if any(k in change and change[k] != stored.get(k) for k in ("model", "member_models")):
                merged["model_source"] = "set by the person on the Swarm panel"
            edited = sb.parse_brief(merged)
            if edited.budget_credits is None:
                # A budget the person cleared: the formula's (R1), shown with its working.
                edited = edited.model_copy(update=await _formula_fields(edited))
            over = swarm_mode.member_cap_refusal(edited.member_cap)
            if over:
                return _refuse("invalid_value", over, 400)
            bad_model = await _model_refusal(request, state.get_slot(sb.chat_of(root)), edited)
            if bad_model is not None:
                return bad_model
            await rt.call(
                root,
                sb.record_brief,
                edited,
                run=sb.run_of(root),
                cap=max_live_runs(),
            )
            if before != edited.budget_credits:
                await _note_decision(
                    state,
                    root,
                    f"run {sb.run_of(root)} budget edited before Start from "
                    f"{_credits(before)} to {_credits(edited.budget_credits)} by the person",
                )
        refused = await _start_run(state, rt, root)
    except sb.SwarmError as exc:
        audit(root, "start", "denied", exc.code)
        return _swarm_error(exc)
    if refused is not None:
        return refused
    events = await rt.events(root)
    return _json({"ok": True, **_view(rt, root, events)})


async def api_chat_swarm_stop(request: web.Request) -> web.Response:
    root, refused = await _panel_gate(request, "swarm.stop")
    if refused is not None:
        return refused
    root, _, bad = await _panel_run(request, root)
    if bad is not None:
        return bad
    rt = _runtime(request)
    done = await rt.finish(root, sb.STATE_STOPPED, "stopped by the person", who=sb.PERSON)
    return _json({"ok": True, "run": sb.run_of(root), "stopped": done})


def _content_disposition(name: str) -> str:
    """An attachment header for a member-chosen *name*: ASCII fallback plus RFC 5987."""
    from urllib.parse import quote

    ascii_name = "".join(c if 32 <= ord(c) < 127 and c not in '"\\;' else "_" for c in name)
    return f"attachment; filename=\"{ascii_name or 'file'}\"; filename*=UTF-8''{quote(name)}"


async def api_chat_swarm_purge(request: web.Request) -> web.Response:
    """POST .../swarm/purge -- delete the folders of this chat's ended runs.

    The one action that deletes run evidence: a chat delete keeps the folders. The
    body must say ``{"confirm": "purge"}``; a run that is proposed or live is left
    alone, and the reply names every folder removed.
    """
    from kiro_crew import swarm_files

    root, refused = await _panel_gate(request, "swarm.purge")
    if refused is not None:
        return refused
    body = await _body(request)
    if isinstance(body, web.Response):
        return body
    if body.get("confirm") != "purge":
        return _refuse("confirm_required", 'send {"confirm": "purge"} to delete the folders', 400)
    roots: list[str] = []
    for key in sb.board_keys(root):
        try:
            events = sb.read_events(key)
        except sb.SwarmError:
            continue
        files = (sb.start_event(events) or {}).get("files")
        if sb.run_state(events) in sb.TERMINAL_STATES and isinstance(files, str) and files:
            roots.append(files)
    removed = await asyncio.to_thread(swarm_files.delete_chat_files, root, roots)
    kept = [r for r in roots if r not in removed]
    audit(
        root, "purge", "ok" if not kept else "partial", f"{len(removed)} removed, {len(kept)} kept"
    )
    return _json({"ok": not kept, "removed": removed, "not_removed": kept})


async def api_chat_swarm_pause(request: web.Request) -> web.Response:
    root, refused = await _panel_gate(request, "swarm.pause")
    if refused is not None:
        return refused
    root, _, bad = await _panel_run(request, root)
    if bad is not None:
        return bad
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
    root, _, bad = await _panel_run(request, root)
    if bad is not None:
        return bad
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
    root, body, bad = await _panel_run(request, root)
    if bad is not None:
        return bad
    to = body.get("to")
    if isinstance(to, bool) or not isinstance(to, (int, float)):
        return _refuse("invalid_value", "to must be a number")
    rt = _runtime(request)
    before = sb.budget_of(await rt.events(root))
    out = await rt.raise_budget(root, float(to))
    if out.get("ok"):
        await _note_decision(
            request.app["state"],
            root,
            f"run {sb.run_of(root)} budget raised from {_credits(before)} to "
            f"{_credits(out.get('budget'))} by the person",
        )
    return _json(out, 200 if out.get("ok") else 409)


def _estimated_note(chat_spend: dict[str, Any]) -> str:
    """What of the run members' spend is estimated (turns cut at a run end with no
    usage row, F1), for a decision line; ``""`` when none."""
    est = float(chat_spend.get("estimated") or 0)
    if not est:
        return ""
    return f" (run members include {est:g} estimated: turns cut at a run end reported no credits)"


def _chat_total_text(chat_spend: dict[str, Any]) -> str:
    """The chat total for a decision line, labelled: the goal's whole spend."""
    return (
        f"chat total spend so far {float(chat_spend.get('total') or 0):g} credits: "
        f"orchestrator {float(chat_spend.get('facilitator') or 0):g}, run members "
        f"{float(chat_spend.get('members') or 0):g}, workers "
        f"{float(chat_spend.get('workers') or 0):g}"
    ) + _estimated_note(chat_spend)


FINAL_GOAL_TOTAL_PREFIX: Final[str] = "final goal total"
#: What only Kiro Crew's own final-total line holds (an orchestrator line that says
#: "final goal total" is never replaced).
FINAL_GOAL_TOTAL_MARK: Final[str] = "(the goal's spend, written by Kiro Crew"


async def note_final_goal_total(state: Any, rt: swarm_runtime.SwarmRuntime, chat: str) -> str:
    """Write the goal's reconciled final total to ``notes/decisions.md``; the line, or
    ``""`` when none is due.

    Called once the orchestrator's turn after a run end or a goal close has settled.
    None is due while a run is live or proposed or the goal's ledger has an open item,
    or when this goal's line already carries the same figures. Every goal gets one,
    with a swarm run or not (internal ffac02c, F1). The figure is the goal's own spend
    since it opened (orchestrator, run members, workers), with the whole chat's total
    beside it; one line per goal, a later one for the same goal replaces it.
    """
    from kiro_crew import swarm_files
    from kiro_crew.dashboard.handlers import work_ledger as ledger_routes

    states = await asyncio.to_thread(sb.run_states, chat)
    if any(st in sb.LIVE_STATES or st == sb.STATE_PROPOSED for st in states.values()):
        return ""
    if await asyncio.to_thread(ledger_routes.has_own_ledger, chat):
        if await asyncio.to_thread(lambda: ledger_routes.list_own_items(chat, open_only=True)):
            return ""
    key = sb.board_key(chat, max(states) if states else 1)
    files = await asyncio.to_thread(_run_files_root, state, key)
    if not files:
        return ""
    since = await asyncio.to_thread(goal_opened_at, files)
    events = await rt.events(key) if states else []
    chat_spend = (await asyncio.to_thread(_view, rt, key, events)).get("chat_spend") or {}
    # The chat's first goal runs from the chat's start: its figure is the chat's own.
    goal = (
        {
            k: round(float(chat_spend.get(k) or 0.0), 4)
            for k in ("facilitator", "members", "workers", "total", "estimated")
            if k != "estimated" or chat_spend.get("estimated")
        }
        if since is None
        else await goal_spend(rt, chat, since)
    )
    tag = (
        time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(since))
        if since is not None
        else "the chat's start"
    )
    marker = f"{FINAL_GOAL_TOTAL_MARK} for the goal since {tag},"
    line = (
        f"{FINAL_GOAL_TOTAL_PREFIX} {goal['total']:g} credits {marker} after the "
        f"orchestrator's last turn settled): orchestrator {goal['facilitator']:g}, run "
        f"members {goal['members']:g}, workers {goal['workers']:g}; whole chat "
        f"{float(chat_spend.get('total') or 0):g}"
    ) + _estimated_note(goal)
    path = swarm_files.notes_dir(files) / "decisions.md"
    try:
        prior = [ln for ln in path.read_text(encoding="utf-8").splitlines() if marker in ln]
    except OSError:
        prior = []
    if len(prior) == 1 and prior[0].endswith(line):
        return ""
    # One line per goal: an earlier total of this goal (written before it went on)
    # is replaced; another goal's line stays.
    await asyncio.to_thread(swarm_files.drop_lines, files, "decisions.md", marker)
    await _note_decision(state, key, line)
    return line


def current_goal_total_line(state: Any, chat: str) -> str:
    """The newest final-total line Kiro Crew wrote in the chat's decisions.md, ``""``.
    Blocking."""
    from kiro_crew import swarm_files

    files = _run_files_root(state, chat)
    if not files:
        return ""
    try:
        text = (swarm_files.notes_dir(files) / "decisions.md").read_text(encoding="utf-8")
    except OSError:
        return ""
    lines = [ln for ln in text.splitlines() if FINAL_GOAL_TOTAL_MARK in ln]
    return lines[-1].lstrip("- ") if lines else ""


def goal_opened_at(files: str) -> float | None:
    """When the chat's current (or just closed) goal opened; ``None`` for the chat's
    first goal, which runs from the chat's start. Blocking."""
    from kiro_crew import swarm_files

    goal = swarm_files.read_goal(files)
    at = goal.get("at") if goal.get("state") == "open" else goal.get("opened")
    return float(at) if isinstance(at, (int, float)) else None


async def goal_spend(
    rt: swarm_runtime.SwarmRuntime, chat: str, since: float | None
) -> dict[str, float]:
    """The goal's own spend since *since* (``None``: the whole chat): the orchestrator's
    usage rows, the members of the runs it started and its workers' usage rows."""
    from kiro_crew.dashboard.handlers import work_ledger as ledger_routes

    def _rows() -> tuple[float, float]:
        fac = _usage_total(chat, since=since)
        workers = 0.0
        if ledger_routes.has_own_ledger(chat):
            for it in ledger_routes.list_own_items(chat):
                key = str(getattr(it, "worker_session_key", "") or "")
                if key:
                    workers += _usage_total(key, since=since)
        return fac, workers

    try:
        fac, workers = await asyncio.to_thread(_rows)
    except Exception:
        logger.debug("swarm: goal spend rows not read for %s", chat, exc_info=True)
        fac, workers = 0.0, 0.0
    members = 0.0
    estimated = 0.0
    for run in await asyncio.to_thread(sb.run_numbers, chat):
        key = sb.board_key(chat, run)
        events = await rt.events(key)
        start = sb.start_event(events) or {}
        if since is not None and float(start.get("at") or 0.0) < since:
            continue
        led = rt.budgets.get(key)
        if led is not None:
            members += sum(v for k, v in led.settled_by.items() if k != chat)
            continue
        spend = await asyncio.to_thread(_final_spend_event, key)
        members += sum(float(v) for k, v in (spend.get("by") or {}).items() if k != sb.FACILITATOR)
        estimated += float(spend.get("estimated") or 0.0)
    out = {
        "facilitator": round(fac, 4),
        "members": round(members, 4),
        "workers": round(workers, 4),
        "total": round(fac + members + workers, 4),
    }
    if estimated:
        out["estimated"] = round(estimated, 4)
    return out


def _notes_view(view: dict[str, Any], state: Any, key: str) -> None:
    """Open requests and the person's post destinations, for Status (e2e v4)."""
    from kiro_crew import swarm_files

    try:
        files = _run_files_root(state, key) if state is not None else ""
    except Exception:
        files = ""
    if not files:
        view["requests"] = []
        view["closed_requests"] = []
        view["destinations"] = []
        view["goal"] = {}
        view["plan"] = ""
        view["plan_steps"] = []
        return
    every = swarm_files.read_requests(files)
    view["requests"] = [r for r in every if r.get("state") == "open"]
    # How each closed request closed, and by whom, for the orchestrator to report
    # (internal ac4bbd4).
    view["closed_requests"] = [
        {k: r.get(k) for k in ("id", "what", "state", "answer", "closed_by", "closed_at")}
        for r in every
        if r.get("state") != "open"
    ]
    view["goal"] = swarm_files.read_goal(files)
    view["plan"] = swarm_files.read_plan(files)[:4000]
    view["plan_steps"] = _steps_view(swarm_plan.read(swarm_files.notes_dir(files)))
    view["destinations"] = sorted(swarm_files.read_destinations(files))
    view["poster_dry_run"] = swarm_mode.poster_dry_run()


async def _facilitator_request(
    state: Any, rt: swarm_runtime.SwarmRuntime, chat: str, body: dict[str, Any]
) -> web.Response:
    """``swarm_request``: open a request for a person, or close one they answered."""
    from kiro_crew import swarm_files

    files = await asyncio.to_thread(_run_files_root, state, chat)
    if not files:
        return _refuse("no_workspace", "this chat has no workspace for its notes folder", 409)
    action = body.get("action")
    if action == "open":
        what = str(body.get("what") or "").strip()
        owner = str(body.get("owner") or "").strip()
        unblocks = str(body.get("unblocks") or "").strip()
        if not what or not owner or not unblocks:
            return _refuse("invalid_value", "action=open needs what, owner and unblocks")
        row = await asyncio.to_thread(
            lambda: swarm_files.open_request(
                files,
                what=what[:1000],
                owner=owner[:120],
                due=str(body.get("due") or "").strip()[:60],
                unblocks=unblocks[:600],
                now=rt.clock(),
            )
        )
        audit(chat, "request_opened", "ok", str(row["id"]))
        return _json({"ok": True, "request": row})
    if action == "answer":
        rid = str(body.get("id") or "").strip()
        answer = str(body.get("answer") or "").strip()
        if not rid or not answer:
            return _refuse("invalid_value", "action=answer needs id and answer")
        rows = await asyncio.to_thread(swarm_files.read_requests, files)
        this = next((r for r in rows if r.get("id") == rid), {})
        dup = str(body.get("duplicate_of") or "").strip()
        if not dup:
            # The same question already answered: this one closes as its duplicate,
            # not as a second answer from the chat (internal e2e v9, Grok nit).
            want = " ".join(str(this.get("what") or "").lower().split())
            dup = next(
                (
                    str(r.get("id"))
                    for r in rows
                    if r.get("id") != rid
                    and r.get("state") == "answered"
                    and want
                    and " ".join(str(r.get("what") or "").lower().split()) == want
                ),
                "",
            )
        source = str(body.get("source") or "chat").strip()
        by = (
            f"duplicate of {dup}"
            if dup
            else "the person (on Status)" if source == "status" else "the person (in the chat)"
        )
        closed = await asyncio.to_thread(
            lambda: swarm_files.close_request(
                files,
                rid,
                answer=answer[:2000],
                by=by,
                now=rt.clock(),
                state="duplicate" if dup else "answered",
            )
        )
        if closed is None:
            return _refuse("not_open", f"no open request {rid}", 409)
        audit(chat, "request_answered", "ok", rid)
        return _json({"ok": True, "request": closed})
    return _refuse("invalid_value", "action must be open or answer")


async def api_chat_swarm_answer(request: web.Request) -> web.Response:
    """POST .../swarm/answer -- the person answers an open request on the panel.

    Closes it in notes/requests.md and wakes the orchestrator with the answer.
    """
    from kiro_crew import swarm_files

    root, refused = await _panel_gate(request, "swarm.answer")
    if refused is not None:
        return refused
    body = await _body(request)
    if isinstance(body, web.Response):
        return body
    rid = str(body.get("id") or "").strip()
    answer = str(body.get("answer") or "").strip()
    if not rid or not answer:
        return _refuse("invalid_value", "id and answer are needed")
    state = request.app["state"]
    rt = _runtime(request)
    files = await asyncio.to_thread(_run_files_root, state, root)
    if not files:
        return _refuse("no_workspace", "this chat has no workspace for its notes folder", 409)
    row = await asyncio.to_thread(
        lambda: swarm_files.close_request(
            files, rid, answer=answer[:2000], by="the person (on Status)", now=rt.clock()
        )
    )
    if row is None:
        return _refuse("not_open", f"no open request {rid}", 409)
    audit(root, "request_answered", "ok", rid)
    await rt.wake_facilitator(
        sb.board_key(root, max(sb.run_states(root) or {1: ""})),
        f"the person answered request {rid} ({row.get('what')}): {answer[:500]}",
        urgent=True,
    )
    return _json({"ok": True, "request": row})


_POST_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,79}$")


async def _poster_call(request: web.Request, state: Any, slot: Any) -> web.Response:
    """A poster worker's ``swarm_publish`` (e2e v4): one post, to a destination the
    person listed, once per dedupe key; written to posts.md in dry run."""
    from kiro_crew import swarm_files

    body = await _body(request)
    if isinstance(body, web.Response):
        return body
    if body.get("op") != "publish":
        return _refuse("invalid_value", "a poster may call only swarm_publish", 403)
    chat = str(getattr(slot, "_created_by", "") or "")
    if not swarm_mode.slot_is_swarm_root(state.get_slot(chat)):
        audit(slot.key, "poster_publish", "denied", "not_swarm_dispatched")
        return _refuse(CODE_NOT_A_SWARM, "this poster was not opened by a Swarm mode chat", 403)
    files = await asyncio.to_thread(_run_files_root, state, chat)
    if not files:
        return _refuse("no_workspace", "the chat has no workspace for its notes folder", 409)
    destination = str(body.get("destination") or "").strip().removeprefix("slack:")
    key = str(body.get("key") or "").strip()
    text = str(body.get("text") or "").strip()
    if not _POST_KEY_RE.match(key) or not text or len(text) > 4000:
        return _refuse("invalid_value", "key (letters, digits, . _ : -) and text are needed")
    listed = await asyncio.to_thread(swarm_files.read_destinations, files)
    if destination not in listed:
        audit(slot.key, "poster_publish", "denied", "destination_not_listed")
        swarm_runtime.PUBLISH_OUTCOMES[slot.key] = (
            "refused",
            f"swarm_publish refused destination_not_listed: slack:{destination} is not in "
            "notes/destinations.md",
        )
        return _refuse(
            "destination_not_listed",
            f"slack:{destination} is not in the chat's notes/destinations.md (only the "
            "person edits that file)",
            403,
        )
    pending = {i["key"] for k, i in swarm_runtime.POST_INTENTS.items() if k != slot.key}
    posted = await asyncio.to_thread(swarm_files.posted_keys, files)
    if key in posted or key in pending:
        audit(slot.key, "poster_publish", "denied", "duplicate_key")
        return _refuse("duplicate_key", f"key {key} was already posted (notes/posts.md)", 409)
    if swarm_mode.poster_dry_run():
        await asyncio.to_thread(
            lambda: swarm_files.append_post(
                files, key=key, destination=destination, mode="dry-run", text=text
            )
        )
        audit(slot.key, "poster_publish", "ok", f"dry-run {key}")
        swarm_runtime.PUBLISH_OUTCOMES[slot.key] = ("ok", f"dry-run post {key} recorded")
        return _json(
            {
                "ok": True,
                "dry_run": True,
                "next": "Dry run: the post is in notes/posts.md and nothing is sent. Do not "
                "call the Slack tool; report done with work_report.",
            }
        )
    swarm_runtime.POST_INTENTS[slot.key] = {
        "key": key,
        "destination": destination,
        "text": text,
        "thread": str(body.get("thread") or ""),
        "files": files,
    }
    audit(slot.key, "poster_publish", "ok", f"approved {key}")
    swarm_runtime.PUBLISH_OUTCOMES[slot.key] = ("ok", f"post {key} approved")
    return _json(
        {
            "ok": True,
            "dry_run": False,
            "next": f"Approved: call the Slack post tool once with channel {destination} and "
            "exactly this text"
            + (f" (thread_ts {body.get('thread')})" if body.get("thread") else "")
            + ", then report done.",
        }
    )


def worker_bound_to_open_item(chat: str, worker: str) -> bool:
    """Whether session *worker* is bound to an open item on *chat*'s own ledger.
    Blocking (reads the ledger); a failed read answers ``False``."""
    from kiro_crew import session_ledger
    from kiro_crew.dashboard.handlers import work_ledger as ledger_routes

    try:
        key = session_ledger.ledger_key(chat)
        mine = session_ledger.ledger_key(worker)
        if not ledger_routes.has_own_ledger(key):
            return False
        return any(
            str(getattr(it, "worker_session_key", "") or "") in (mine, worker)
            for it in ledger_routes.list_own_items(key, open_only=True)
        )
    except Exception:  # noqa: BLE001 - an unreadable ledger keeps the card
        logger.debug("swarm: binding of %s not read", worker, exc_info=True)
        return False


async def _keep_plan(state: Any, rt: swarm_runtime.SwarmRuntime, chat: str, plan: str) -> None:
    """``swarm_status plan=...``: the remaining steps of a multi-step plan in
    notes/plan.md, read back on every wake (e2e v6, GPT M2); a plan after a closed
    goal opens a new one."""
    from kiro_crew import swarm_files

    files = await asyncio.to_thread(_run_files_root, state, chat)
    if not files:
        return
    await asyncio.to_thread(swarm_files.write_plan, files, plan)
    await reopen_goal(state, rt, chat)


async def _folders(state: Any, key: str, *, run: bool) -> dict[str, str]:
    """The chat's folders for ``swarm_status``: the run's folder (when a run exists),
    the chat's notes folder and the folder every run of the chat goes in, so the
    orchestrator names real paths in a worker's acceptance (internal 9a118d6)."""
    files = await asyncio.to_thread(_run_files_root, state, key)
    if not files:
        return {}
    out = {
        "chat_runs_folder": str(Path(files).parent),
        "notes_folder": str(_notes_of(files)),
    }
    if run:
        out["run_folder"] = files
    return out


def _notes_of(files: str) -> Path:
    from kiro_crew import swarm_files

    return swarm_files.notes_dir(files)


def worker_output_path(notes: Path, title: str) -> Path:
    """Where Kiro Crew writes a Swarm worker's done report: ``notes/workers/<slug of
    its item title>.md``, a file a machine-checkable bar can name before the dispatch
    (internal e2e v9, GPT M5)."""
    slug = re.sub(r"[^a-z0-9]+", "-", str(title or "").lower()).strip("-")[:60] or "worker"
    return notes / "workers" / f"{slug}.md"


def write_worker_output(notes: Path, title: str, item: Any, failed: str = "") -> Path:
    """Write a worker's done report (title, status, outcome, summary, artifacts),
    atomically: to its :func:`worker_output_path` when the requested effect happened;
    to ``<that>.failed.md`` when *failed* names why it did not, so the step's file bar
    does not pass (e2e v10, GPT M6). The worker's own words, as data."""
    import os

    path = worker_output_path(notes, title)
    if failed:
        path = path.with_name(path.stem + ".failed.md")
    path.parent.mkdir(parents=True, exist_ok=True)
    artifacts = getattr(item, "artifacts", None) or {}
    body = [
        f"# {' '.join(str(title).split())}",
        "",
        f"status: {getattr(item, 'status', '')}",
        f"outcome: {'failed: ' + failed if failed else 'done'}",
        f"reported: {getattr(item, 'last_report_at', '')}",
        "",
        str(getattr(item, "summary", "") or ""),
    ]
    if isinstance(artifacts, dict) and artifacts:
        body += ["", "artifacts:"] + [f"- {k}: {v}" for k, v in sorted(artifacts.items())]
    tmp = path.with_suffix(".md.tmp")
    tmp.write_text("\n".join(body) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


def _plan_notes(state: Any, chat: str) -> Path | None:
    """The chat's notes folder, ``None`` when it has no workspace. Blocking."""
    from kiro_crew import swarm_files

    files = _run_files_root(state, chat) if state is not None else ""
    return swarm_files.notes_dir(files) if files else None


def _steps_view(plan: dict[str, Any]) -> list[dict[str, Any]]:
    """Each plan step for Status: its state, what holds it and what it waits on."""
    out = []
    for step in plan.get("steps") or []:
        waits = [d["id"] for d in swarm_plan.open_deps(plan, step)]
        out.append(
            {
                **{k: step.get(k) for k in ("id", "title", "state", "item", "run", "note")},
                "held_by": step.get("held_by") or "",
                "waits_on": waits if step.get("state") == swarm_plan.WAITING else [],
            }
        )
    return out


async def _keep_steps(
    state: Any, rt: swarm_runtime.SwarmRuntime, chat: str, steps: Any, step: Any
) -> str:
    """``swarm_status steps=[...]`` (the goal's plan) or ``step={id, state}`` (one
    step the orchestrator settles itself, e.g. a person task); ``""`` or why refused."""
    notes = await asyncio.to_thread(_plan_notes, state, chat)
    if notes is None:
        return "this chat has no workspace for its notes"
    before: dict[str, Any] = {}
    if steps is not None:
        # The plan it replaces (or the one an early close just ended): a step with the
        # same id keeps its fallback unless the new plan sets one (e2e v8, GPT M2).
        before = await asyncio.to_thread(swarm_plan.read, notes)
        # A plan after a closed goal is the new goal's: the old one is archived first.
        await reopen_goal(state, rt, chat)
    async with rt.lock(swarm_runtime.plan_lock_key(chat)):
        try:
            if steps is not None:
                plan = {"steps": swarm_plan.parse_steps(steps)}
                swarm_plan.keep_fallbacks(plan, before)
            else:
                plan = await asyncio.to_thread(swarm_plan.read, notes)
                if not plan:
                    return "this chat has no plan steps; send steps=[...] first"
                swarm_plan.update(plan, step)
        except swarm_plan.PlanError as exc:
            return str(exc)
        await asyncio.to_thread(swarm_plan.write, notes, plan)
    if steps is not None:
        await _note_decision(
            state,
            chat,
            "plan: "
            + (
                "; ".join(
                    f"{s['id']} {s['title']}"
                    + (f" (after {', '.join(s['after'])})" if s["after"] else "")
                    for s in plan["steps"]
                )
                or "cleared (no plan steps)"
            ),
        )
    # The orchestrator made this change itself: no wake about it (internal ffac02c),
    # only the close of a goal whose last step it settled.
    await rt.plan_changed(chat)
    return ""


async def _plan_gate(
    state: Any, chat: str, step: dict[str, Any] | None, plan: dict[str, Any]
) -> str:
    """Why a dispatch or run for *step* waits, ``""`` when it may go. Work that names
    no step is outside the plan (a mail reader the goal did not list) and goes; so
    does everything after the plan's goal has closed (internal 9a118d6, F3)."""
    if step is None or plan.get("closed") or await _goal_closed(state, chat):
        return ""
    return swarm_plan.wait_text(plan, step)


async def _goal_closed(state: Any, chat: str) -> bool:
    from kiro_crew import swarm_files

    files = await asyncio.to_thread(_run_files_root, state, chat)
    if not files:
        return False
    goal = await asyncio.to_thread(swarm_files.read_goal, files)
    return goal.get("state") == "closed"


async def dispatch_plan_refusal(
    state: Any, caller_key: str, title: str, *, acceptance: Any = None
) -> web.Response | None:
    """A Swarm mode orchestrator's ``work_dispatch`` for a plan step whose dependency is
    open, or that names no step of a planned goal (e2e v7, GPT M2). ``None`` admits;
    every other caller, and a chat with no plan steps, is admitted at once."""
    root = swarm_mode.swarm_root_of(state, caller_key)
    if root is None:
        return None
    chat = str(getattr(root, "key", "") or "")
    notes = await asyncio.to_thread(_plan_notes, state, chat)
    plan = await asyncio.to_thread(swarm_plan.read, notes) if notes is not None else {}
    step = swarm_plan.step_of_title(plan, title) if plan else None
    if isinstance(acceptance, dict) and acceptance.get("kind") == "human_approval":
        # A person gate on a worker's result is a person ask the goal did not plan
        # unless its step says so (internal e2e v9, GPT M5).
        if step is None or not step.get("person"):
            audit(chat, "work_dispatch", "denied", "unplanned_person_gate")
            path = worker_output_path(notes, title) if notes is not None else None
            return _refuse(
                "unplanned_person_gate",
                "a human_approval acceptance asks the person to approve this worker's "
                "result, which this goal did not plan (no plan step marked person: true "
                "names it). Use a machine-checkable bar instead"
                + (
                    f': {{"kind": "file", "path": "{path}"}}; Kiro Crew writes the '
                    "worker's done report there"
                    if path is not None
                    else ", such as a file the worker's report produces"
                )
                + ". Ask the person through a planned person step (swarm_request) only.",
                409,
            )
    if not plan:
        return None
    why = await _plan_gate(state, chat, step, plan)
    if not why:
        return None
    audit(chat, "work_dispatch", "denied", "plan_step")
    return _refuse(
        "plan_step_waits",
        why + ". Start a step only once the steps it waits on settle; a held step "
        "holds only the steps after it that depend on it.",
        409,
    )


async def plan_start_refusal(state: Any, chat: str, step_id: str) -> str:
    """``swarm_start`` on a planned goal: it names a ready step (``step=``)."""
    notes = await asyncio.to_thread(_plan_notes, state, chat)
    plan = await asyncio.to_thread(swarm_plan.read, notes) if notes is not None else {}
    if not plan:
        return ""
    return await _plan_gate(state, chat, swarm_plan.by_id(plan, step_id) if step_id else None, plan)


async def bind_plan_run(
    state: Any, rt: swarm_runtime.SwarmRuntime, chat: str, step_id: str, run: int
) -> None:
    """The step a run was started for runs while the run does; it settles with it."""
    notes = await asyncio.to_thread(_plan_notes, state, chat)
    if notes is None:
        return
    async with rt.lock(swarm_runtime.plan_lock_key(chat)):
        plan = await asyncio.to_thread(swarm_plan.read, notes)
        step = swarm_plan.by_id(plan, step_id)
        if step is None:
            return
        step["run"] = run
        step["state"] = swarm_plan.RUNNING
        await asyncio.to_thread(swarm_plan.write, notes, plan)


async def reopen_goal(state: Any, rt: swarm_runtime.SwarmRuntime, chat: str) -> None:
    """After a closed goal, the orchestrator's next start, dispatch or plan is a new
    goal: Status shows it open again and decisions.md says so."""
    from kiro_crew import swarm_files

    files = await asyncio.to_thread(_run_files_root, state, chat)
    if not files:
        return
    raw_at = swarm_files.read_goal(files).get("at")
    closed_at = float(raw_at) if isinstance(raw_at, (int, float)) else rt.clock()
    reopened = await asyncio.to_thread(swarm_files.reopen_goal_after_close, files, rt.clock())
    if reopened:
        # Plan steps belong to one goal: the closed goal's plan is archived beside its
        # notes, and the new goal starts with none (internal 9a118d6, F3).
        notes = swarm_files.notes_dir(files)
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(closed_at))
        async with rt.lock(swarm_runtime.plan_lock_key(chat)):
            kept = await asyncio.to_thread(
                swarm_plan.archive, notes, notes / "goals" / f"goal-closed-{stamp}"
            )
        await _note_decision(
            state,
            chat,
            "a new goal starts after the closed one"
            + (f"; the closed goal's plan is kept at {kept}" if kept else ""),
        )


async def close_goal(
    state: Any, rt: swarm_runtime.SwarmRuntime, chat: str, reason: str
) -> dict[str, Any]:
    """Close the chat's goal (``swarm_status close_goal=<reason>``): every still-open
    worker item is closed ``abandoned`` with the reason, every open person request is
    closed, and the final goal total is written now and again once the orchestrator's
    turn settles (internal build on d7e841e: a blocked item left open kept the total
    stale). Runs are not touched. ``{"items", "requests", "refused"}``."""
    from kiro_crew import session_ledger, swarm_files
    from kiro_crew.crew_log import emit as crew_log_emit
    from kiro_crew.dashboard.handlers import work_ledger as ledger_routes

    key = session_ledger.ledger_key(chat)
    items: list[str] = []
    workers: list[str] = []
    refused = ""
    open_items = await asyncio.to_thread(
        lambda: (
            ledger_routes.list_own_items(key, open_only=True)
            if ledger_routes.has_own_ledger(key)
            else []
        )
    )
    for item in open_items or []:
        item_id = str(getattr(item, "item_id", "") or "")
        if not item_id:
            continue
        unit, refusal = ledger_routes._acting_unit(state, key, "swarm_goal_close", item_id)
        if refusal is not None or unit is None:
            refused = f"item {item_id} could not be closed (the work log is not writable)"
            continue
        cleaned = crew_log_emit.safe_work_fields(
            {
                "action": "close",
                "item_id": item_id,
                "state": "abandoned",
                "decision": f"The goal was closed: {reason}",
            }
        )
        resp = await ledger_routes._record_conductor_write(
            state, key, unit, "close", cleaned, operation="swarm_goal_close"
        )
        if resp.status == 200:
            items.append(item_id)
            if getattr(item, "worker_session_key", ""):
                workers.append(str(item.worker_session_key))
        else:
            refused = f"item {item_id} could not be closed ({resp.status})"
    requests: list[str] = []
    files = await asyncio.to_thread(_run_files_root, state, chat)
    # One close line per goal: a close of a goal Kiro Crew already closed records
    # nothing new (e2e v10, GPT N3).
    already = bool(files) and (
        (await asyncio.to_thread(swarm_files.read_goal, files)).get("state") == "closed"
    )
    if files:
        for row in await asyncio.to_thread(swarm_files.read_requests, files):
            if row.get("state") != "open":
                continue
            done = await asyncio.to_thread(
                functools.partial(
                    swarm_files.close_request,
                    files,
                    str(row.get("id")),
                    answer=f"closed with the goal: {reason}",
                    by="the goal close",
                    now=rt.clock(),
                    state="closed",
                )
            )
            if done is not None:
                requests.append(str(row.get("id")))
    if not already or items or requests:
        await _note_decision(
            state,
            chat,
            f"goal closed: {reason}; worker items abandoned: {', '.join(items) or 'none'}; "
            f"person requests closed: {', '.join(requests) or 'none'}",
        )
    audit(chat, "goal_closed", "ok" if not refused else "partial", f"{len(items)} items")
    # Each abandoned worker's running turn, and every member turn of the goal's runs,
    # is stopped; the chat stays watched until they have all ended, then the line is
    # rewritten (internal build on b9a7ee4: a worker's turn settled 7 min later).
    if files and not already:
        await asyncio.to_thread(
            functools.partial(
                swarm_files.write_goal,
                files,
                "closed",
                rt.clock(),
                reason=reason,
                # Kept so the goal's own total reads from when it opened (ffac02c F1).
                opened=goal_opened_at(files),
            )
        )
    stopped = await rt.stop_goal_turns(sb.chat_of(chat), workers)
    # Every worker session of the goal is closed once its turn ends, not only the
    # abandoned ones' turns stopped: an open mail reader kept its relay and Outlook
    # server running (internal b62cbe3).
    every = await asyncio.to_thread(
        lambda: (
            [
                str(getattr(i, "worker_session_key", "") or "")
                for i in ledger_routes.list_own_items(key)
            ]
            if ledger_routes.has_own_ledger(key)
            else []
        )
    )
    rt.close_goal_workers(sb.chat_of(chat), sorted({*workers, *every}))
    total = await note_final_goal_total(state, rt, chat)
    return {
        "items": items,
        "requests": requests,
        "refused": refused,
        "stopped": stopped,
        "total_line": total,
    }


async def _set_orchestrator_model(state: Any, chat: str, model: str) -> web.Response | None:
    """Set the orchestrator's own model for the goal (``swarm_status
    orchestrator_model=...``): the chat's model picker's own transaction, applied at
    the end of the orchestrator's turn; recorded in decisions.md. A refusal on error."""
    from kiro_crew.dashboard.chat_api.agent_switch import SlotAgentSwitchCaller
    from kiro_crew.dashboard.chat_api.slot_model import switch_slot_model

    slot = state.get_slot(chat)
    if slot is None:
        return _refuse(CODE_NOT_A_SWARM, "the chat is gone", 404)
    resp = await switch_slot_model(state, slot, chat, model, SlotAgentSwitchCaller.for_turn(slot))
    if resp.status >= 400:
        try:
            body = resp.body
            raw = body if isinstance(body, (bytes, str)) else b"{}"
            reason = str(json.loads(raw).get("error") or "refused")
        except Exception:  # noqa: BLE001
            reason = "refused"
        return _refuse("model_unavailable", f"orchestrator_model {model}: {reason}", 409)
    await _note_decision(state, chat, f"orchestrator model set to {model} for the goal")
    return None


def chat_model(state: Any, chat: str) -> str:
    """The model a Swarm mode chat runs on: its own pick (the orchestrator's model),
    else its newest run's model, else ``""`` (the gateway default)."""
    slot = state.get_slot(chat) if state is not None else None
    own = str(getattr(slot, "model", "") or "").strip()
    if own and own != "auto":
        return own
    try:
        states = sb.run_states(chat)
        if states:
            brief = sb.brief_of(sb.read_events(sb.board_key(chat, max(states)))) or {}
            return str(brief.get("model") or "").strip()
    except Exception:  # noqa: BLE001 - no run read: the gateway default
        logger.debug("swarm: chat model not read for %s", chat, exc_info=True)
    return ""


async def side_worker_model(state: Any, caller_key: str, agent: str) -> str:
    """The model a worker a Swarm mode orchestrator opens runs on when the dispatch
    names none: the chat's (:func:`chat_model`), recorded in decisions.md; ``""``
    for any other caller (e2e v5, Grok N9)."""
    root = swarm_mode.swarm_chat_of_caller(state, caller_key)
    if root is None:
        return ""
    chat = str(getattr(root, "key", "") or "")
    rt = swarm_runtime._RUNTIME
    if rt is not None:
        await reopen_goal(state, rt, chat)
    model = chat_model(state, chat)
    if model:
        await _note_decision(state, chat, f"{agent} opens on {model}, the chat's model")
    return model


def _credits(value: Any) -> str:
    """A budget figure for a decision line: ``none`` for no budget."""
    return f"{float(value):g}" if isinstance(value, (int, float)) else "none"


async def api_chat_swarm_recruit(request: web.Request) -> web.Response:
    """POST .../swarm/recruit -- research mode's Add member (the person's button)."""
    root, refused = await _panel_gate(request, "swarm.recruit")
    if refused is not None:
        return refused
    root, body, bad = await _panel_run(request, root)
    if bad is not None:
        return bad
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
    root, body, bad = await _panel_run(request, root)
    if bad is not None:
        return bad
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


async def _run_files(request: web.Request, op: str) -> tuple[str, list[str], web.Response | None]:
    """``(files root, slots, refusal)`` of the run the query names, for the Files tab.

    The root is the one the run recorded on its own start event, so only this
    chat's runs are ever read.
    """
    root, refused = await _panel_gate(request, op)
    if refused is not None:
        return "", [], refused
    key, _, bad = await _panel_run(request, root, with_body=False)
    if bad is not None:
        return "", [], bad
    try:
        events = await _runtime(request).events(key)
    except sb.BoardCorrupt as exc:
        return "", [], _refuse("board_corrupt", exc.message, 409)
    start = sb.start_event(events) or {}
    files = start.get("files")
    from kiro_crew import swarm_files

    if not isinstance(files, str) or not files or not swarm_files.is_run_root(files, root):
        return "", [], _refuse("no_files", "this run has no folders (it has not started)", 404)
    return files, list(sb.slots_of(events)), None


async def api_chat_swarm_files(request: web.Request) -> web.Response:
    """GET .../swarm/files?run=N -- the run's shared folder and each member's own, read-only."""
    from kiro_crew import swarm_files

    files, slots, refused = await _run_files(request, "swarm.files")
    if refused is not None:
        return refused
    listing = await asyncio.to_thread(swarm_files.list_run, files, slots)
    return _json(listing)


async def api_chat_swarm_file(request: web.Request) -> web.StreamResponse:
    """GET .../swarm/file?run=N&path=shared/x.md -- one file, preview-capped; read-only.

    ``download=1`` sends the whole file as an attachment. The path is relative to
    the run's folder and must stay inside ``shared/`` or ``members/``; ``..``, an
    absolute path and a link leaving the run are refused.
    """
    from kiro_crew import swarm_files

    files, _, refused = await _run_files(request, "swarm.file")
    if refused is not None:
        return refused
    rel = request.query.get("path", "")
    try:
        if request.query.get("download") == "1":
            target, _size = await asyncio.to_thread(swarm_files.read_whole, files, rel)
            return web.FileResponse(
                target,
                headers={
                    "Content-Disposition": _content_disposition(target.name),
                    "Content-Type": "application/octet-stream",
                    "X-Content-Type-Options": "nosniff",
                },
            )
        out = await asyncio.to_thread(swarm_files.read_file, files, rel)
    except swarm_files.PathRefused as exc:
        audit(request.match_info.get("slot", ""), "file_read", "denied", exc.code)
        return _refuse(exc.code, exc.message, 404 if exc.code == "not_a_file" else 400)
    except OSError:
        return _refuse("not_a_file", "the file could not be read", 404)
    return _json(out)
