"""Swarm mode's gateway runtime: dispatcher, wakes, run timer, budget, hold, end of run.

Swarm-only gateway code (``docs/request-for-change/rfc-swarm-mode.md`` 5.3-5.7,
5.13). One :class:`SwarmRuntime` per gateway, started at boot when the
``swarm_mode`` Feature Preview is on and stopped when it goes off. It runs one
loop, ``tick`` once a second, over every live board:

* **Run timer** (5.7): the deadline, the earliest quiet-period deadline of an open
  proposal and, in research mode, the current check deadline, all read from the
  board, so a restart re-arms them by reading the board again. A ``proposed`` board
  arms nothing.
* **Dispatcher** (5.3 step 4): opens each ``planned`` slot with ``create_session``
  as the facilitator (5.3a), on the facilitator's resolved backend, with no
  failover. Membership comes only from the board.
* **Wakes** (5.6): one per member per 60 s, at most 12 an hour, run-level events
  exempt; text built by :func:`wake_text` from validated ids only.
* **Budget** (5.4): a sampler reads each live swarm turn's in-flight credits; the
  settled spend is reconciled from the per-turn usage store; admission is
  :func:`admit_turn`, called from the turn dispatch gate; the drain stops running
  member and checker turns.
* **Hold** (5.4): ``swarm_hold`` reasons for Pause, the budget limit and expiry,
  owed turns handed back with Resume all's own ``_hand_back``.

Nothing here is reached for a slot no board names: :func:`admit_turn` answers
"admitted" from one dict lookup for every other chat.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import re
import time
import uuid
from types import SimpleNamespace
from collections.abc import Callable
from pathlib import Path
from typing import Any, Final

from kiro_crew import swarm_board as sb
from kiro_crew import swarm_board_views as sbv
from kiro_crew import swarm_hold, swarm_mode

logger = logging.getLogger(__name__)

#: Runtime ids the swarm accepts after resolution: Kiro CLI (``""``) and KAS.
ACCEPTED_BACKENDS: Final[frozenset[str]] = frozenset({"", "kas"})
#: Start is refused in delivery steps before the budget gate and member specs land
#: (5.10a). Flipped on once their tests passed (see the implementation plan).
START_ENABLED: bool = True
TICK_SECS: Final[float] = 1.0
SETTLE_EVERY_SECS: Final[float] = 10.0
#: Credits per second one running member turn is held at before this run's model has a
#: measured rate (only for a backend that bills a turn when it ends; a backend that
#: streams credits is read as it bills). Conservative: an over-read stops a run a little
#: early, an under-read lets the first turns pass the budget (e2e v2: Opus members
#: billed about 0.075/s against a 0.03 prior and ended 62% over).
SPEND_RATE_PRIOR: Final[float] = 0.1
#: A model's rate before any member turn of it has settled on this gateway: credits
#: per second of turn, matched by substring of the model id, first match wins. Set
#: high on purpose: an over-read stops a run a little early, an under-read passes the
#: budget (smoke on 84dd73d: Opus members billed 0.075/s; the gateway-wide rate,
#: which counts idle and orchestrator turns, read 0.031/s).
MODEL_RATE_TABLE: Final[tuple[tuple[str, float], ...]] = (
    ("opus", 0.09),
    ("gpt-5", 0.07),
    ("grok", 0.06),
    ("sonnet", 0.05),
    # Haiku members measured 0.0034/s (0.204 credits per member-minute over 8 turns,
    # smoke on a256c83); 0.015 was 4x that and held a fresh gateway's 5-credit run on
    # its in-flight estimate (B4). Still about 2x the measurement.
    ("haiku", 0.006),
)
#: A settled member turn shorter than this is a wake or an idle read, not work: it
#: teaches no rate.
RATE_MIN_TURN_SECS: Final[float] = 20.0
#: The rate is learned from this many of the model's most recent settled member turns,
#: the newest weighted most (linear weights 1..N).
RATE_RECENT_TURNS: Final[int] = 8
#: Settled Swarm member turns per model: ``{model: {(session, ts): (at, credits, secs)}}``.
#: shortcut: in memory only, so a gateway restart falls back to the table until a
#: member turn settles; persist it if restarts mid-goal turn out to matter.
_MODEL_TURNS: dict[str, dict[tuple[str, str], tuple[float, float, float]]] = {}
#: Every settled member turn's cost per model, short ones included (e2e v8, Opus N27):
#: ``model -> {(session, ts): (at, credits)}``.
_MODEL_TURN_COSTS: dict[str, dict[tuple[str, str], tuple[float, float]]] = {}


def _resolve_model(model: str) -> str:
    """The model id a run's members run on: the brief's, else the gateway default."""
    if model and model != "auto":
        return model
    try:
        from kiro_crew.config.loader import KiroCrewConfig

        return str(KiroCrewConfig.load().agent.model or "")
    except Exception:
        return ""


def _table_rate(model: str) -> float:
    """The conservative default for *model*: :data:`MODEL_RATE_TABLE`, else
    :data:`SPEND_RATE_PRIOR`."""
    low = model.lower()
    for needle, rate in MODEL_RATE_TABLE:
        if needle in low:
            return rate
    return SPEND_RATE_PRIOR


def record_member_turn(
    model: str, session: str, ts: str, at: float, credits: float, secs: float
) -> None:
    """Teach *model*'s rate one settled Swarm member turn (idempotent per turn).

    Only member turns reach here (never the orchestrator's); a turn shorter than
    :data:`RATE_MIN_TURN_SECS` or with no credits is ignored.
    """
    if model and credits > 0:
        costs = _MODEL_TURN_COSTS.setdefault(model, {})
        costs[(session, ts)] = (at, credits)
        if len(costs) > 4 * RATE_RECENT_TURNS:
            for old in sorted(costs, key=lambda k: costs[k][0])[
                : len(costs) - 4 * RATE_RECENT_TURNS
            ]:
                costs.pop(old, None)
    if not model or secs < RATE_MIN_TURN_SECS or credits <= 0:
        return
    turns = _MODEL_TURNS.setdefault(model, {})
    turns[(session, ts)] = (at, credits, secs)
    if len(turns) > 4 * RATE_RECENT_TURNS:
        for old in sorted(turns, key=lambda k: turns[k][0])[: len(turns) - 4 * RATE_RECENT_TURNS]:
            turns.pop(old, None)


def model_rate(model: str) -> float:
    """Credits a second one running member turn on *model* is estimated to bill.

    Learned from the model's :data:`RATE_RECENT_TURNS` most recent settled Swarm member
    turns (credits over turn wall time, newest weighted most); before any, the
    conservative per-model default (:func:`_table_rate`). The live estimate, the start
    floor and the raise figure all read it. Never blocks (*model* already resolved).
    """
    recent = sorted((_MODEL_TURNS.get(model) or {}).values())[-RATE_RECENT_TURNS:]
    if not recent:
        return _table_rate(model)
    credits = sum((i + 1) * c for i, (_, c, _s) in enumerate(recent))
    secs = sum((i + 1) * d for i, (_, _c, d) in enumerate(recent))
    return credits / secs if secs > 0 else _table_rate(model)


def member_minute_rate(model: str) -> tuple[float, str]:
    """``(credits per active member-turn-minute, source)`` for *model* (``swarm_sizing``).

    Learned: :func:`model_rate` x 60 once a member turn of *model* has settled on this
    gateway (member turns only, keyed by the model each member ran on). Before that,
    the owner's table prior (``swarm_sizing.MEMBER_MINUTE_PRIOR``), else this module's
    per-second table x 60. Never blocks (*model* already resolved and seeded).
    """
    from kiro_crew import swarm_sizing

    recent = sorted((_MODEL_TURNS.get(model) or {}).values())[-RATE_RECENT_TURNS:]
    if recent:
        return model_rate(model) * 60.0, f"learned from {len(recent)} member turns"
    prior = swarm_sizing.prior_rate(model)
    if prior is not None:
        return prior, "table prior"
    return _table_rate(model) * 60.0, "table prior"


#: Models already seeded from this gateway's past member turns (``seed_model_turns``).
_SEEDED: set[str] = set()
#: How many recent boards and days of usage the seed reads.
SEED_BOARDS: Final[int] = 32
SEED_DAYS: Final[float] = 7.0


def seed_model_turns(model: str) -> int:
    """Teach *model*'s rate from this gateway's own past Swarm member turns of it, once
    per process, when none has settled yet: the first hold of a run otherwise rests
    on the table default (e2e v6, Opus N22: 0.09/s against a real 0.062/s). Reads the
    newest :data:`SEED_BOARDS` boards' member sessions. Blocking; the turns taught."""
    if not model or model in _SEEDED or _MODEL_TURNS.get(model):
        return 0
    _SEEDED.add(model)
    taught = 0
    try:
        from datetime import datetime

        from kiro_crew.dashboard.handlers.usage_spend import slot_turn_usage

        keys = sorted(sb.list_board_keys())[-SEED_BOARDS:]
        for key in keys:
            try:
                events = sb.read_events(key)
            except sb.SwarmError:
                continue
            brief_model = str((sb.brief_of(events) or {}).get("model") or "")
            if brief_model and brief_model != model:
                continue
            for row in sb.slots_of(events).values():
                session = row.get("session")
                if not session or row.get("role") != sb.ROLE_MEMBER:
                    continue
                for use in slot_turn_usage(session, SEED_DAYS):
                    c, d, ts = use.get("credits"), use.get("duration_ms"), use.get("ts") or ""
                    if use.get("model") not in (None, "", model):
                        continue
                    if not isinstance(c, (int, float)) or not isinstance(d, (int, float)):
                        continue
                    try:
                        at = datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()
                    except ValueError:
                        continue
                    before = len(_MODEL_TURNS.get(model) or {})
                    record_member_turn(model, session, str(ts), at, float(c), float(d) / 1000.0)
                    taught += len(_MODEL_TURNS.get(model) or {}) - before
    except Exception:
        logger.debug("swarm: model rate seed failed for %s", model, exc_info=True)
    return taught


def model_turn_cost(model: str) -> float | None:
    """What one settled member turn on *model* costs: the median of its recent turns,
    short ones included, so one long first turn does not set it; ``None`` before any
    (e2e v8, Opus N27)."""
    import statistics

    recent = sorted((_MODEL_TURN_COSTS.get(model) or {}).values())[-RATE_RECENT_TURNS:]
    if not recent:
        return None
    return float(statistics.median(c for _, c in recent))


def model_turn_secs(model: str) -> float:
    """The length of one member turn on *model*: the weighted mean of its recent settled
    member turns (as :func:`model_rate`), else :data:`START_TURN_SECS`."""
    recent = sorted((_MODEL_TURNS.get(model) or {}).values())[-RATE_RECENT_TURNS:]
    if not recent:
        return START_TURN_SECS
    weights = sum(range(1, len(recent) + 1))
    return sum((i + 1) * d for i, (_, _c, d) in enumerate(recent)) / weights


def model_rate_prior(model: str, now: float) -> float:
    """:func:`model_rate` for a brief's *model* (``""`` or ``auto``: the gateway
    default). Blocking (resolving the default reads the config). *now* is unused and
    kept for the callers' signature."""
    del now
    return model_rate(_resolve_model(model))


WAKE_MIN_GAP_SECS: Final[float] = 60.0
#: How long a member's approval card may stay open before the orchestrator is woken
#: once to tell the person.
CARD_WAKE_SECS: Final[float] = 120.0
#: How much of a waiting card's input a wake carries.
CARD_INPUT_CHARS: Final[int] = 160


def card_what(wait: dict[str, Any]) -> str:
    """`` for <tool> (<input>)`` naming a waiting card's call, ``""`` when unknown."""
    tool = str(wait.get("tool") or "")
    given = str(wait.get("input") or "")
    if not tool and not given:
        return ""
    return f" for {tool or 'a tool'}" + (f" ({given})" if given else "")


#: How long after a hold's stopped turns have all ended (and one settle has run)
#: before Kiro Crew checks whether the settled spend leaves room to release it.
HOLD_RELEASE_SETTLE_SECS: Final[float] = 20.0
#: An orchestrator steer this soon after Kiro Crew's fallback to the same worker is
#: a duplicate answer, recorded on the step.
FALLBACK_DUPLICATE_SECS: Final[float] = 120.0
#: The longest a hold's wake waits for its stopped turns to settle; past it the wake
#: says the hold may lift by itself (e2e v7, Opus N24).
HOLD_WAKE_WAIT_SECS: Final[float] = 60.0
#: A real hold with nothing in flight this long wakes the orchestrator once more, so
#: the person hears of it before the time limit (e2e v7, Opus N25).
HOLD_IDLE_WAKE_SECS: Final[float] = 120.0
#: A real hold with no raise this long after its idle wake ends the run as expired
#: (held), instead of idling to the time limit (e2e v8, Opus N25).
HOLD_END_SECS: Final[float] = 600.0
#: How long every member of a running run may be idle, with no open proposal, before
#: the orchestrator is woken once.
IDLE_WAKE_SECS: Final[float] = 120.0
#: How long after an ended run's final spend its member sessions are settled once more.
LATE_SETTLE_SECS: Final[float] = 120.0
#: How long the orchestrator must be idle after a run ended before Kiro Crew writes
#: the chat's final goal total: its last turn's usage row lands at the turn's end.
GOAL_CLOSE_SETTLE_SECS: Final[float] = 30.0
WAKE_MAX_PER_HOUR: Final[int] = 12
DISPATCH_RETRY_SECS: Final[float] = 10.0
CANCEL_GRACE_SECS: Final[float] = 10.0
#: An ended run's final settle waits this long after the end, and for its member
#: turns to stop, so the usage rows of the turns the end stopped are counted.
FINAL_SETTLE_DELAY_SECS: Final[float] = 15.0
#: ... but no longer than this; a later usage row is not the run's.
FINAL_SETTLE_GRACE_SECS: Final[float] = 120.0
#: Seed deliveries that may fail before a member is closed and replaced.
SEED_ATTEMPTS: Final[int] = 3
#: How long a member's start is given to bring its MCP servers up before the
#: host's free memory is read again to measure what one member costs.
MEMBER_SETTLE_SECS: Final[float] = 20.0
#: A gap longer than this between two runtime heartbeats is gateway downtime.
DOWNTIME_MIN_SECS: Final[float] = 30.0
HEARTBEAT_EVERY_SECS: Final[float] = 10.0
WAKE_PREFIX: Final[str] = "[Swarm update]"
#: What a wake reason may contain: Kiro Crew's words and validated board ids.
_SAFE_REASON_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9 :;,.@()#_-]{1,200}$")


def wake_text(reasons: list[str], board: str = "") -> str:
    """The one wake formatter (5.6): Kiro Crew's words plus validated ids only.

    A reason that is not plain id text is dropped, so no member's free text can reach
    another member's prompt even if a caller passed one. Each reason names the event's
    board seq (``#523``); *board*, the run's board log copy Kiro Crew wrote, is named
    so the member can read those lines (it is Kiro Crew's own path, never member text).
    """
    safe = [r for r in reasons if isinstance(r, str) and _SAFE_REASON_RE.match(r)]
    body = "; ".join(dict.fromkeys(safe)) or "the board changed"
    where = f" or read those lines in the board log {board}" if board else ""
    return f"{WAKE_PREFIX} {body}. Call swarm_read for the run state and what changed{where}."


#: What a facilitator wake keeps of its reasons; anything else becomes a space.
_WAKE_UNSAFE_RE: Final[re.Pattern[str]] = re.compile(r"[^A-Za-z0-9 :;,.@()#_/'?=+%-]")
#: The longest facilitator wake text Kiro Crew writes.
FAC_WAKE_MAX_CHARS: Final[int] = 900


def facilitator_wake_text(reason: str) -> str:
    """A wake for the facilitator, from Kiro Crew's own words.

    Characters outside a plain set become spaces and the text is cut at
    :data:`FAC_WAKE_MAX_CHARS`; a reason is never swapped for a generic line, which
    hid what a wake was for (a person's answer, a file path in a card, a worker's
    report: e2e v5 N20, v6 M2)."""
    safe = " ".join(_WAKE_UNSAFE_RE.sub(" ", reason or "").split())[:FAC_WAKE_MAX_CHARS]
    safe = safe or "the swarm board changed"
    return f"{WAKE_PREFIX} {safe}. Call swarm_status and tell the person what they need to know."


def audit(root: str, action: str, outcome: str = "ok", detail: str = "") -> None:
    """One SEL row per swarm event (section 7), on the path the work ledger uses."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=f"swarm:{root}",
            operation=f"swarm.{action}",
            outcome=outcome,
            source="gateway",
            resources=detail[:500],
        )
    except Exception:
        logger.debug("swarm audit %s failed", action, exc_info=True)


def provider_for(state: Any, slot: Any) -> Any:
    """The live provider of *slot*, by its effective session key, else its slot key."""
    sessions = getattr(state, "sessions", None)
    if sessions is None or slot is None:
        return None
    keys: list[str] = []
    try:
        from kiro_crew.dashboard.chat_utils_slots import effective_session_key

        keys.append(effective_session_key(slot))
    except Exception:
        pass
    keys.append(getattr(slot, "key", ""))
    for key in keys:
        if not key:
            continue
        try:
            provider = sessions.get_provider(key)
        except Exception:
            provider = None
        if provider is not None:
            return provider
    return None


def resolved_backend(state: Any, slot: Any) -> tuple[str | None, str]:
    """The slot's resolved runtime backend and a refusal reason (5.1).

    A live session answers with the backend it runs on; a live provider whose
    capabilities name no backend fails closed. Before a session is live, a pick
    resolves through the selection gate and no pick resolves to the configured
    ``agent.acp_backend``.
    """
    from kiro_crew.agent_sdk.backends import backend_from_stored, resolve_selected_backend

    provider = provider_for(state, slot)
    if provider is not None:
        caps = getattr(provider, "capabilities", None)
        backend = getattr(caps, "backend", None)
        if not isinstance(backend, str):
            return None, "the live session names no backend"
        return backend, ""
    stored = getattr(slot, "backend", "") or ""
    try:
        if stored:
            return resolve_selected_backend(backend_from_stored(stored)), ""
        from kiro_crew.config.loader import KiroCrewConfig

        return str(KiroCrewConfig.load().agent.acp_backend or ""), ""
    except Exception as exc:  # noqa: BLE001
        return None, f"backend could not be resolved: {exc}"


def backend_refusal(state: Any, slot: Any) -> str:
    """``""`` when *slot* resolves to Kiro CLI or KAS, else why not."""
    backend, why = resolved_backend(state, slot)
    if backend is None:
        return why
    if backend not in ACCEPTED_BACKENDS:
        return f"swarm sessions run only on Kiro CLI or KAS; this one resolves to {backend!r}"
    return ""


def _turn_errored(slot: Any) -> bool:
    """Whether *slot* is idle and its last transcript row is an error (``msg-err``)."""
    if getattr(slot, "running", False):
        return False
    rows = getattr(slot, "messages", None) or []
    # The last conversational row; status and bookkeeping rows after it are skipped.
    for row in reversed(rows):
        if not isinstance(row, dict) or row.get("role") not in _TURN_ROLES:
            continue
        return row.get("role") == "error" or "msg-err" in str(row.get("cls") or "")
    return False


_TURN_ROLES: Final[frozenset[str]] = frozenset({"user", "assistant", "inject", "error", "tool"})


def raise_floor(needed: float) -> float:
    """The smallest raise (to the cent) above the stop rule's figure *needed*: what the
    panel shows and what a raise must reach to release the hold."""
    import math

    return (math.floor(needed * 100 + 1e-9) + 1) / 100


#: The turn length a start's minimum budget assumes for one member turn.
START_TURN_SECS: Final[float] = 60.0


def model_reserve(
    model: str,
    margin_floor: float,
    rate_floor: float,
    *,
    rate: float | None = None,
    margin_seen: float = 0.0,
    rate_seen: float = 0.0,
) -> float:
    """The reserve ``R`` for one running member turn on *model* (5.4): what it may still
    bill after a stop. An estimate, not a bound (the budget is best-effort).

    For a known model the rate part is the model's measured :func:`model_rate` (or
    *rate*, when the caller already holds it, so a start floor reads one figure) and
    the margin (one call step) at most one of its settled turns
    (:func:`model_turn_cost`, else its rate over :func:`model_turn_secs`). The brief's
    floors (0.5 + 0.05/s, R = 1.3) stay the cap: before, they applied to every model,
    so 3 Haiku members (about 0.2 credits a turn, 0.0034/s) reserved 3.9 and a
    5-credit run was held before its seed turns ended (B4, smoke on a256c83).
    shortcut: a model dearer than the floors (Opus) keeps R = 1.3 as before; let the
    measured rate raise it too if Opus holds come late. A streaming backend's observed
    step and rate (*margin_seen*, *rate_seen*) still raise it. With no model the
    brief's floors apply as before.
    """
    if not model:
        margin, step_rate = margin_floor, rate_floor
    else:
        step_rate = model_rate(model) if rate is None else rate
        turn = model_turn_cost(model)
        if turn is None:
            turn = step_rate * model_turn_secs(model)
        margin = min(margin_floor, turn)
        step_rate = min(rate_floor, step_rate)
    return sb.Reserve(
        margin=max(margin, margin_seen),
        rate=max(step_rate, rate_seen),
        turn_grace=CANCEL_GRACE_SECS,
    ).value


def smallest_budget(
    brief: sb.Brief, allowance: float, rate: float | None = None, model: str = ""
) -> float:
    """The smallest budget a run can start on (5.4): the stop rule's own figure
    (:func:`sb.stop_line`) with nothing spent and every member at start running, plus
    one member turn at the run model's rate (*rate*, credits a second, over
    :data:`START_TURN_SECS`). Below it the run is held before any member's first turn
    can finish (e2e v2: 4 credits for 2 members held at 0.03 spent). The reserve is
    the resolved run *model*'s (:func:`model_reserve`), the brief's floors without one."""
    reserve = model_reserve(model, brief.margin_floor, brief.rate_floor, rate=rate)
    line = sb.stop_line(
        settled=0.0,
        in_flight=(),
        reserve=reserve,
        running=max(1, int(brief.members_at_start)),
        allowance_unspent=allowance,
    )
    return round(line + (rate or 0.0) * START_TURN_SECS, 2)


def _estimated_fields(
    unbilled: list[dict[str, Any]], names: dict[str, str], by: dict[str, float]
) -> dict[str, Any]:
    """The final ``spend`` event's estimated part for *unbilled* turns, added into *by*
    (each slot's share); ``{}`` when every turn is billed by a usage row (F1)."""
    if not unbilled:
        return {}
    est_by: dict[str, float] = {}
    for u in unbilled:
        name = names.get(str(u["session"]), str(u["session"]))
        est_by[name] = round(est_by.get(name, 0.0) + float(u["credits"]), 4)
    for name, v in est_by.items():
        by[name] = round(by.get(name, 0.0) + v, 4)
    return {
        "estimated": round(sum(est_by.values()), 4),
        "estimated_by": est_by,
        "estimated_turns": unbilled,
    }


def author_can_fix(row: dict[str, Any]) -> bool:
    """Whether a proposal's missing evidence is its author's to fix: a citation with no
    line range, or no citation at all; never another member's read (Opus N31)."""
    return any(
        "has no line range" in g or "cites no source lines" in g
        for g in row.get("evidence_missing") or []
    )


def others_must_read(row: dict[str, Any]) -> bool:
    """Whether a proposal waits on a non-author's ``cite_read``."""
    return any("was not read by" in g for g in row.get("evidence_missing") or [])


def proposal_state_text(events: list[dict[str, Any]], now: float) -> str:
    """Each proposal's state in one line, for an end report: status, endorsements of
    voters, open challenges and missing evidence."""
    rows = sb.evaluate_proposals(events, now)
    if not rows:
        return "no proposal was made"
    names = sb.names_of(events)
    parts = []
    for pid, r in rows.items():
        part = (
            f"{pid} by {names.get(str(r['by']), r['by'])} {r['status']} "
            f"({len(r['counted_endorsers'])} of {len(r['live_voters'])} voters endorsed"
        )
        if r["open_challenges"]:
            part += "; challenged by " + ", ".join(
                str(names.get(c["by"], c["by"])) for c in r["open_challenges"]
            )
        if r.get("evidence_missing"):
            part += "; missing: " + "; ".join(r["evidence_missing"])
        parts.append(part + ")")
    return "proposals: " + "; ".join(parts)


#: The start of a hold release's member wake; a raise drops one still pending (N33).
_RELEASE_TEXT: Final[str] = "the budget hold is released"

#: Who a pre-approved raise is logged as: the person, through the brief they approved.
PRE_APPROVED_WHO: Final[str] = "person (pre-approved in the brief)"


class _Budget:
    """In-memory budget ledger for one run (5.4); the board records state changes only."""

    def __init__(self, brief: dict[str, Any]) -> None:
        self.settled = 0.0
        self.settled_by: dict[str, float] = {}
        self.in_flight: dict[str, float] = {}
        self.margin = float(brief.get("margin_floor") or sb.DEFAULT_MARGIN_FLOOR)
        self.rate = float(brief.get("rate_floor") or sb.DEFAULT_RATE_FLOOR)
        #: The brief's floors, and the largest call step and rate a streaming backend
        #: showed (``observe``): what :func:`model_reserve` sizes the reserve from.
        self.margin_floor = self.margin
        self.rate_floor = self.rate
        self.margin_seen = 0.0
        self.rate_seen = 0.0
        self.last_seen: dict[str, tuple[float, float]] = {}
        self.facilitator_spent_after = 0.0
        self.over = 0.0
        self.last_settle = 0.0
        #: When each running turn was first seen, and the billing-stats object the
        #: last ended turn left behind (a new turn's first sample may still read it).
        self.turn_start: dict[str, float] = {}
        self.ended_stats: dict[str, int] = {}
        #: A running turn's time spent waiting on a person's approval card: when the
        #: current wait began, and the seconds of earlier waits in this turn. A wait
        #: adds no estimate (the model is not running while the card is open).
        self.wait_since: dict[str, float] = {}
        self.waited: dict[str, float] = {}
        #: The run's resolved model id (set when the ledger opens): whose settled
        #: member turns :meth:`spend_rate` learns from.
        self.model = ""
        #: The settled figure the last live ``spend`` event carried.
        self.last_spend_event = 0.0
        #: Each member turn seen, oldest first: ``[start, last live figure]``. A turn
        #: cut at the run end may report no credits and write no usage row; the final
        #: spend books this figure for it, flagged estimated (F1).
        self.turns: dict[str, list[list[float]]] = {}
        #: The usage-row times the last settle read, per session.
        self.stamps: dict[str, list[float]] = {}

    def reserve(self) -> float:
        """``R`` for one running turn of the run's model (:func:`model_reserve`)."""
        return model_reserve(
            self.model,
            self.margin_floor,
            self.rate_floor,
            margin_seen=self.margin_seen,
            rate_seen=self.rate_seen,
        )

    def spend_rate(self) -> float:
        """Credits per second one running member turn is estimated to bill: the run
        model's :func:`model_rate`, the same figure the start floor used. An estimate,
        not a bound (the budget is best-effort)."""
        return model_rate(self.model)

    def observe(
        self,
        key: str,
        credits: float,
        now: float,
        *,
        stats_id: int | None = None,
        estimate: bool = False,
        waiting: bool = False,
    ) -> None:
        """One live reading of *key*'s running turn.

        A backend that bills only when a turn ends (KAS) reads 0 credits all turn:
        such a member turn is held at its elapsed time times :meth:`spend_rate`, so the
        budget stop and the reserve act while the run is live. A figure still on the
        previous turn's stats object is that turn's, not this one's. Only a rise seen
        after a nonzero reading in the same turn (a backend that streams credits)
        teaches the reserve's margin and rate: a whole turn's bill arriving at once is
        not a per-call step.
        """
        if key not in self.turn_start:
            self.turns.setdefault(key, []).append([now, 0.0])
        self.turn_start.setdefault(key, now)
        if stats_id is not None and stats_id == self.ended_stats.get(key):
            credits = 0.0
        prev = self.last_seen.get(key)
        if prev is not None and prev[1] > 0 and credits >= prev[1]:
            step = credits - prev[1]
            dt = max(now - prev[0], 1e-3)
            self.margin = max(self.margin, step)
            self.rate = max(self.rate, step / dt)
            self.margin_seen = max(self.margin_seen, step)
            self.rate_seen = max(self.rate_seen, step / dt)
        self.last_seen[key] = (now, credits)
        if waiting:
            self.wait_since.setdefault(key, now)
        elif key in self.wait_since:
            self.waited[key] = self.waited.get(key, 0.0) + now - self.wait_since.pop(key)
        if credits <= 0 and estimate:
            paused = self.waited.get(key, 0.0) + (now - self.wait_since.get(key, now))
            credits = max(0.0, now - self.turn_start[key] - paused) * self.spend_rate()
        self.in_flight[key] = credits
        if key in self.turns:
            self.turns[key][-1][1] = credits

    def unbilled(self) -> list[dict[str, Any]]:
        """The member turns no usage row bills, each with its last live figure: a row
        stamped in ``[start, next turn's start)`` bills a turn. shortcut: two turns
        that start and end between samples read as one; per-turn ids would split them."""
        out: list[dict[str, Any]] = []
        for key, turns in self.turns.items():
            stamps = self.stamps.get(key, [])
            for i, (start, credits) in enumerate(turns):
                nxt = turns[i + 1][0] if i + 1 < len(turns) else None
                if credits > 0 and not any(start <= t and (nxt is None or t < nxt) for t in stamps):
                    out.append(
                        {"session": key, "start": start, "next": nxt, "credits": round(credits, 4)}
                    )
        return out

    def end_turn(
        self,
        key: str,
        now: float | None = None,
        *,
        stats_id: int | None = None,
        member: bool = False,
    ) -> None:
        self.turn_start.pop(key, None)
        self.wait_since.pop(key, None)
        self.waited.pop(key, None)
        if stats_id is not None:
            self.ended_stats[key] = stats_id
        self.in_flight.pop(key, None)
        self.last_seen.pop(key, None)


class SwarmRuntime:
    """The gateway's swarm runtime (one per gateway)."""

    def __init__(self, state: Any, *, clock: Callable[[], float] = time.time) -> None:
        self.state = state
        self.clock = clock
        self._task: asyncio.Task[None] | None = None
        self._locks: dict[str, asyncio.Lock] = {}
        self._events: dict[str, tuple[tuple[int, int], list[dict[str, Any]]]] = {}
        self._roots: set[str] = set()
        #: session key -> root, for every bound member, checker and facilitator.
        self.index: dict[str, str] = {}
        self.budgets: dict[str, _Budget] = {}
        self._dispatching: set[tuple[str, str]] = set()
        self._retry_at: dict[tuple[str, str], float] = {}
        #: Pending wake reasons per session: ``(reason, exempt)``, or
        #: ``(reason, exempt, True)`` once the hourly cap has held it back.
        self._wake_pending: dict[str, list[tuple[Any, ...]]] = {}
        #: Per run: the board log copy members read (``sbv.publish_board``).
        self.board_paths: dict[str, str] = {}
        self._wake_sent: dict[str, list[float]] = {}
        #: When each session last got a wake that only non-exempt reasons caused: what
        #: the hourly cap counts (an exempt wake never uses up the cap).
        self._wake_capped: dict[str, list[float]] = {}
        #: Per run: wake reasons the hourly cap held back for later (never deleted).
        self.wakes_deferred: dict[str, int] = {}
        self._draining: dict[str, float] = {}
        #: Ended roots whose members are already closed, waiting for the final settle.
        self._ended: set[str] = set()
        self.dispatch_refusals: dict[tuple[str, str], str] = {}
        #: Per run: the last memory-floor hold that kept a member from opening.
        self.memory_holds: dict[str, dict[str, float]] = {}
        #: The host's free memory as the last tick read it, beside the member floor
        #: and the measured per-member cost: the gateway-wide admission every chat's
        #: member start passes (``_dispatch_paced``), shown on every Status tab.
        self.host_memory: dict[str, float] = {}
        self._host_read_at = 0.0
        #: Ended runs whose facilitator wake waits for the final settle.
        self._end_wake_pending: set[str] = set()
        #: Chats that had a run, watched for the rest of the process: ``{chat: when the
        #: orchestrator was first seen idle}`` (0 while it runs, -1 once this idle spell
        #: was settled). Each settled idle spell with nothing open writes or rewrites the
        #: chat's one final goal total line (e2e v4, GPT M1; smoke on b055d84).
        self._goal_watch: dict[str, float] = {}
        #: The worker and member sessions a goal's close stopped, per chat: the final
        #: total waits until none of them runs (``_goal_close_tick``).
        self._goal_close_keys: dict[str, set[str]] = {}
        #: Ended runs owed one more settle: ``{root: when}`` (``_late_settle_tick``).
        self._late_settle: dict[str, float] = {}
        #: Members' open approval cards per run at the last tick, the cards open at a
        #: run's end, and the cards that already woke the orchestrator.
        self._card_waits: dict[str, dict[str, dict[str, Any]]] = {}
        self._end_waits: dict[str, list[dict[str, Any]]] = {}
        self._card_woken: set[tuple[str, str]] = set()
        #: Swarm mode chats whose work ledger is watched, each item's last seen
        #: ``(state, status, last report)``, and when the ledgers were last read.
        self._ledger_watch: set[str] = set()
        self._ledger_seen: dict[tuple[str, str], tuple[str, str, str]] = {}
        self._ledger_read_at = 0.0
        #: Worker reports seen as they are recorded (``on_worker_report``), and when
        #: the orchestrator last steered each of its own workers.
        self._report_tasks: set[asyncio.Task[None]] = set()
        #: A closed goal's worker sessions, closed once their turns have ended.
        self._goal_close_sessions: dict[str, set[str]] = {}
        #: Chats whose orchestrator closed its goal itself, owed one wake with the
        #: final total once it is written (internal ac4bbd4, F2).
        self._own_close: set[str] = set()
        self._steered: dict[str, float] = {}
        #: Fallbacks Kiro Crew sent: worker -> (when, chat, step id).
        self._fallback_sent: dict[str, tuple[float, str, str]] = {}
        #: Held runs whose stopped turns have all ended: when that was seen.
        self._hold_quiet: dict[str, float] = {}
        #: Holds whose orchestrator wake waits for the stopped turns to settle (when
        #: the hold began), holds found real once settled (when), and real holds that
        #: already sent their idle wake (e2e v7, Opus N24/N25).
        self._hold_wake: dict[str, float] = {}
        self._hold_real: dict[str, float] = {}
        self._hold_idle_woken: set[str] = set()
        #: Runs whose idle-hold reminder went out: at most one per run (Opus N29).
        self._hold_reminded: set[str] = set()
        #: Runs whose idle members already woke the orchestrator once (``_idle_wake``).
        self._idle_woken: set[str] = set()
        #: Proposals whose missing citations every member was told about.
        self._evidence_told: set[tuple[str, str, tuple[str, ...]]] = set()
        #: ``session -> (pending approval ids, first seen)``: a member waiting on a
        #: person's approval card, shown on the panel (e2e v1).
        self._approval_waits: dict[str, tuple[frozenset[str], float]] = {}
        #: Member turns a hold found waiting on an approval card: never stopped by it.
        self._spared: set[str] = set()
        #: Member starts are serialized host-wide, so the memory floor is read once
        #: per member, after the one before it has brought its servers up.
        self._start_lock: asyncio.Lock | None = None
        #: What one member costs in host memory (GB), measured on each start and
        #: seeded from ``agent.swarm_member_cost_gb``.
        self.member_cost_gb: float | None = None
        self.member_settle_secs: float = MEMBER_SETTLE_SECS
        self._seed_failures: dict[tuple[str, str], int] = {}
        self._place_failures: dict[tuple[str, str], int] = {}
        self._close_failed: set[str] = set()
        #: Slot moves waiting for a close to succeed: ``(root, slot) -> (session, moves)``.
        #: The board never moves a slot past a session it could not close.
        self._retire_pending: dict[
            tuple[str, str], tuple[str, list[tuple[str, dict[str, Any]]]]
        ] = {}
        self._close_retry_at: dict[str, float] = {}
        #: Sessions a dispatch created that no board names and that are not closed yet:
        #: ``(root, slot) -> session``. The slot is not dispatched again until it is gone.
        self._unrecorded: dict[tuple[str, str], str] = {}
        self._heartbeat_at: float = 0.0
        self._fac_pending: dict[str, list[str]] = {}
        self._fac_wake_at: dict[str, float] = {}

    # ── lifecycle ──────────────────────────────────────────────────────────

    def start(self) -> None:
        """Start the tick loop (idempotent)."""
        if self._task is not None and not self._task.done():
            return
        swarm_hold.ensure_loaded()
        self._roots = set(sb.list_board_keys())
        self._task = asyncio.get_event_loop().create_task(self._loop(), name="swarm-runtime")
        logger.info("swarm runtime started (%d boards)", len(self._roots))

    async def stop(self) -> None:
        """Stop the loop; nothing else changes."""
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def _loop(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("swarm runtime tick failed", exc_info=True)
            await asyncio.sleep(TICK_SECS)

    def lock(self, root: str) -> asyncio.Lock:
        """*root*'s in-process write lock, one per event loop (the file lock spans processes)."""
        key = f"{root}@{id(asyncio.get_running_loop())}"
        lk = self._locks.get(key)
        if lk is None:
            lk = self._locks[key] = asyncio.Lock()
        return lk

    def track(self, root: str) -> None:
        self._roots.add(root)

    # ── board access ───────────────────────────────────────────────────────

    async def events(self, root: str) -> list[dict[str, Any]]:
        """*root*'s events, cached by file size and mtime. Raises ``BoardCorrupt``."""
        path = sb.events_path(root)

        def _read() -> tuple[tuple[int, int], list[dict[str, Any]]] | None:
            try:
                st = path.stat()
            except FileNotFoundError:
                return None
            sig = (st.st_size, st.st_mtime_ns)
            cached = self._events.get(root)
            if cached is not None and cached[0] == sig:
                return cached
            return sig, sb.read_events(root)

        got = await asyncio.to_thread(_read)
        if got is None:
            self._events.pop(root, None)
            return []
        self._events[root] = got
        self._reindex(root, got[1])
        return got[1]

    def _reindex(self, root: str, events: list[dict[str, Any]]) -> None:
        for k in [k for k, r in self.index.items() if r == root]:
            del self.index[k]
        if sb.run_state(events) in sb.LIVE_STATES:
            # Members only: the facilitator orchestrates every run and its workers,
            # so no run's budget or hold gates its turns.
            for key in sb.member_sessions(events):
                self.index[key] = root

    async def call(self, root: str, fn: Callable[..., Any], *args: Any, **kw: Any) -> Any:
        """Run one blocking board function off the loop, then refresh the cache."""
        out = await asyncio.to_thread(functools.partial(fn, root, *args, **kw))
        self._events.pop(root, None)
        await self.events(root)
        return out

    def root_of_member(self, key: str) -> str:
        """The root whose live board names session *key*, or ``""``."""
        root = self.index.get(key, "")
        return root if root and root != key else ""

    # ── admission (called from the turn dispatch gate) ────────────────────

    def admit_turn(self, slot: Any) -> str:
        """``""`` to admit *slot*'s turn, else the refusal reason (5.1, 5.4).

        Every slot no live board names is admitted with no other work.
        """
        key = getattr(slot, "key", "")
        root = self.index.get(key)
        if not root:
            return ""
        refusal = backend_refusal(self.state, slot)
        if refusal:
            audit(root, "turn_refused", "denied", f"{key}: {refusal}")
            return refusal
        cached = self._events.get(root)
        events = cached[1] if cached else []
        budget = sb.budget_of(events)
        ledger = self.budgets.get(root)
        if budget is None or ledger is None:
            return ""
        start = sb.start_event(events) or {}
        allowance = float(start.get("allowance") or 0.0)
        past = sb.run_state(events) == sb.STATE_BUDGET
        others = {k: v for k, v in ledger.in_flight.items() if k != key}
        running = sum(1 for k in others if k != sb.chat_of(root))
        allowance_unspent = max(0.0, allowance - ledger.facilitator_spent_after)
        if past:
            return "the swarm is at its budget"
        ok = sb.admits(
            budget=budget,
            settled=ledger.settled,
            in_flight=others.values(),
            reserve=ledger.reserve(),
            running=running,
            allowance_unspent=allowance_unspent if not past else 0.0,
        )
        if not ok:
            audit(root, "turn_refused", "denied", f"{key}: budget admission")
            return "the swarm's best-effort budget does not admit another turn"
        return ""

    # ── tick ───────────────────────────────────────────────────────────────

    async def tick(self) -> None:
        """One pass over every live board."""
        on = swarm_mode.preview_state()
        if on is None:
            return  # the config could not be read: change nothing until it can
        if not on:
            await self.preview_off()
            return
        await self._heartbeat()
        if self._roots and self.clock() - self._host_read_at >= SETTLE_EVERY_SECS:
            self._host_read_at = self.clock()
            try:
                free, floor = await asyncio.to_thread(
                    lambda: (swarm_mode.host_free_gb(), swarm_mode.member_memory_floor_gb())
                )
                self.host_memory = {
                    "free_gb": round(free, 2),
                    "floor_gb": floor,
                    "cost_gb": round(self.member_cost_gb or 0.0, 2),
                }
            except Exception:
                logger.debug("swarm: host memory not read", exc_info=True)
        for key in sorted(self._close_failed):
            if self.clock() >= self._close_retry_at.get(key, 0.0) and not any(
                k == key for k, _ in self._retire_pending.values()
            ):
                await self._close_session("", key)
        try:
            await self._retry_retires()
        except Exception:
            logger.warning("swarm: a retirement retry failed; it is tried again", exc_info=True)
        try:
            await self._retry_unrecorded()
        except Exception:
            logger.warning("swarm: an unrecorded close retry failed", exc_info=True)
        for chat in list(self._fac_pending):
            if self.clock() - self._fac_wake_at.get(chat, 0.0) >= WAKE_MIN_GAP_SECS:
                await self._flush_facilitator(chat)
        for root in sorted(self._roots):
            try:
                await self.tick_root(root)
            except sb.BoardCorrupt:
                await self._orphans(root, corrupt=True)
            except Exception:
                logger.warning("swarm tick failed for %s", root, exc_info=True)
        try:
            await self._ledger_tick()
        except Exception:
            logger.warning("swarm: the worker ledger pass failed", exc_info=True)
        try:
            await self._late_settle_tick()
        except Exception:
            logger.warning("swarm: the late settle pass failed", exc_info=True)
        try:
            await self._goal_close_tick()
        except Exception:
            logger.warning("swarm: the final goal total pass failed", exc_info=True)

    async def _goal_close_tick(self) -> None:
        """Write a chat's reconciled final goal total once its orchestrator has been
        idle :data:`GOAL_CLOSE_SETTLE_SECS` after a run ended (its last turn's usage
        row has landed). Kiro Crew writes it, not the model, from ``chat_spend.total``;
        a chat whose goal still has a live or proposed run or an open item gets none."""
        now = self.clock()
        for chat in list(self._goal_watch):
            slot = self.state.get_slot(chat)
            if slot is None:
                self._goal_watch.pop(chat, None)
                continue
            closing = self._goal_close_keys.get(chat, set())
            if (
                getattr(slot, "running", False)
                or any(sb.chat_of(r) == chat for r in self._roots)
                or any(getattr(self.state.get_slot(k), "running", False) for k in closing)
            ):
                # Still busy: the orchestrator, a live run, or a turn the goal's close
                # stopped that has not ended yet (its bill lands when it ends).
                self._goal_watch[chat] = 0.0
                continue
            await self._close_goal_sessions(chat)
            if self._goal_watch[chat] < 0:
                continue  # this idle spell is already settled
            since = self._goal_watch[chat] or now
            self._goal_watch[chat] = since
            if now - since < GOAL_CLOSE_SETTLE_SECS:
                continue
            # Kept watched: a later worker report or the goal's close runs the
            # orchestrator again, and its next settled idle spell rewrites the line.
            self._goal_watch[chat] = -1.0
            from kiro_crew.dashboard.handlers import swarm as swarm_routes

            line = await swarm_routes.note_final_goal_total(self.state, self, chat)
            if chat in self._own_close:
                # The orchestrator closed the goal itself: one wake with the figure,
                # never another (the turn it causes is not an own close).
                self._own_close.discard(chat)
                if not line:
                    line = await asyncio.to_thread(
                        swarm_routes.current_goal_total_line, self.state, chat
                    )
                if line:
                    await self.wake_orchestrator(
                        chat,
                        "Kiro Crew wrote the closed goal's total so far to decisions.md: "
                        + line
                        + ". The line is rewritten once this turn settles, to include it: "
                        "quote this as the total so far and point the person to "
                        "decisions.md for the final figure; do not write a total of your own",
                        urgent=True,
                    )

    def note_own_goal_close(self, chat: str) -> None:
        """The orchestrator closed *chat*'s goal itself (``swarm_status close_goal``)."""
        self._own_close.add(chat)
        self._goal_watch.setdefault(chat, 0.0)

    def close_goal_workers(self, chat: str, keys: list[str]) -> None:
        """Close each of a closed goal's worker sessions (the mail reader and its relay
        and Outlook server included) once its turn has ended (internal b62cbe3)."""
        keys = [k for k in keys if k and k != chat]
        if not keys:
            return
        self._goal_close_sessions.setdefault(chat, set()).update(keys)
        self._goal_close_keys.setdefault(chat, set()).update(keys)
        self._goal_watch.setdefault(chat, 0.0)

    async def _close_goal_sessions(self, chat: str) -> None:
        for key in sorted(self._goal_close_sessions.get(chat, set())):
            slot = self.state.get_slot(key)
            if slot is not None and getattr(slot, "running", False):
                continue
            if await self._close_session(chat, key):
                self._goal_close_sessions[chat].discard(key)
        if not self._goal_close_sessions.get(chat):
            self._goal_close_sessions.pop(chat, None)

    async def stop_goal_turns(self, chat: str, worker_keys: list[str]) -> list[str]:
        """Stop the running turns a goal's close leaves behind: each abandoned worker's
        and every member's of the chat's live runs. The chat stays watched until each
        has ended, so the final total includes what they billed. The stopped keys."""
        from kiro_crew.dashboard.chat_handlers import stop_slot_turn

        keys = set(worker_keys)
        for root in list(self._roots):
            if sb.chat_of(root) == chat:
                keys.update(sb.member_sessions(await self.events(root)))
        stopped: list[str] = []
        for key in sorted(keys):
            slot = self.state.get_slot(key)
            if slot is None or not getattr(slot, "running", False):
                continue
            try:
                await stop_slot_turn(self.state, slot, source="swarm:goal_close", escalate=True)
                stopped.append(key)
            except Exception:
                logger.warning("swarm: goal close could not stop %s", key, exc_info=True)
        self._goal_close_keys.setdefault(chat, set()).update(keys)
        self._goal_watch[chat] = 0.0
        return stopped

    async def tick_root(self, root: str) -> None:
        events = await self.events(root)
        if not events:
            self._roots.discard(root)
            return
        now = self.clock()
        state = sb.run_state(events)
        if state in sb.TERMINAL_STATES:
            if await self._end_cleanup(root, events):
                self._roots.discard(root)
                await self._wake_settled(root, state)
            return
        if state == sb.STATE_PROPOSED:
            return
        if root not in self.budgets:
            self.budgets[root] = _Budget(sb.brief_of(events) or {})
            model = str((sb.brief_of(events) or {}).get("model") or "")
            self.budgets[root].model = await asyncio.to_thread(_resolve_model, model)
            await asyncio.to_thread(seed_model_turns, self.budgets[root].model)
            await self._settle(root, events, force=True)
            await self._write_manifest(root)
        # A proposal that already passes ends the run before a hold or the time limit
        # can (e2e v10, Opus N35).
        if await self._accept_if_passing(root, events, now):
            return
        deadline = sb.deadline_of(events)
        if deadline is not None and now >= deadline:
            await self.expire(root)
            return
        await self._sample(root, events, now)
        await self._watch_cards(root, events, now)
        await self._settle(root, events)
        events = await self.events(root)
        state = sb.run_state(events)
        if state in sb.TERMINAL_STATES:
            return
        if state == sb.STATE_RUNNING:
            await self._completion(root, events, now)
            events = await self.events(root)
            await self._idle_wake(root, events, now)
        elif await self._accept_if_passing(root, events, now):
            return
        if sb.run_state(events) == sb.STATE_VERIFYING:
            await self._verification(root, events, now)
            events = await self.events(root)
        await self._watch_members(root, events)
        events = await self.events(root)
        if sb.run_state(events) in (sb.STATE_RUNNING, sb.STATE_VERIFYING):
            await self._dispatch_planned(root, events)
        await self._flush_wakes(root)
        await self._retry_debts(root)

    async def _watch_cards(self, root: str, events: list[dict[str, Any]], now: float) -> None:
        """Keep each member's open approval card on record (for the end wake and
        ``swarm_status``), and wake the orchestrator once per card open longer than
        :data:`CARD_WAKE_SECS` so it tells the person (e2e v6, Opus N23)."""
        names = sb.names_of(events)
        slots = {r["session"]: sid for sid, r in sb.slots_of(events).items() if r["session"]}
        open_now: dict[str, dict[str, Any]] = {}
        for key in sb.member_sessions(events):
            wait = self.approval_wait(key)
            if wait is None:
                continue
            sid = slots.get(key, key)
            row = {**wait, "slot": sid, "name": names.get(sid, sid)}
            open_now[key] = row
            mark = (key, str(wait["approval_id"]))
            if now - float(wait["since"]) >= CARD_WAKE_SECS and mark not in self._card_woken:
                self._card_woken.add(mark)
                what = card_what(wait)
                await self.wake_facilitator(
                    root,
                    f"member {row['name']} has waited {int(now - float(wait['since']))} s on "
                    f"an approval card{what}: tell the person to open it",
                )
        self._card_waits[root] = open_now

    def card_waits(self, root: str) -> list[dict[str, Any]]:
        """Each member's approval card open at the last tick (since, tool), oldest first."""
        return sorted(self._card_waits.get(root, {}).values(), key=lambda w: w["since"])

    async def _evidence_wakes(self, root: str, events: list[dict[str, Any]], now: float) -> None:
        """A proposal with the votes but not the source lines its brief requires: every
        member is told once which citation is missing (e2e v8, GPT M4)."""
        for pid, row in sb.evaluate_proposals(events, now).items():
            gaps = row.get("evidence_missing") or []
            mark = (root, pid, tuple(gaps))
            if row["status"] != "evidence_missing" or mark in self._evidence_told:
                continue
            self._evidence_told.add(mark)
            # Ids and counts only: a citation path is member text and fails the wake
            # formatter, which then dropped this whole reason.
            await self._wake_all(
                root,
                f"proposal {pid} cannot pass yet: {len(gaps)} cited sources lack lines or a "
                "read by another member; see its evidence_missing in swarm_read",
                exempt=True,
            )

    async def _idle_wake(self, root: str, events: list[dict[str, Any]], now: float) -> None:
        """Wake the orchestrator once when a running run's members have all been idle
        :data:`IDLE_WAKE_SECS` with no open proposal, before the run expires (e2e v5,
        GPT m1): it can post a note or plan the next run instead of waiting for expiry."""
        if root in self._idle_woken or sb.run_state(events) != sb.STATE_RUNNING:
            return
        ledger = self.budgets.get(root)
        if ledger is not None and any(k != sb.chat_of(root) for k in ledger.in_flight):
            return
        if any(
            getattr(self.state.get_slot(k), "running", False) for k in sb.member_sessions(events)
        ):
            return
        if any(
            r["status"] in ("open", "challenged")
            for r in sb.evaluate_proposals(events, now).values()
        ):
            return
        last = max((float(e.get("at") or 0.0) for e in events), default=now)
        if now - last < IDLE_WAKE_SECS:
            return
        deadline = sb.deadline_of(events)
        left = f"{int((deadline - now) // 60)} min left" if deadline else "no time limit"
        self._idle_woken.add(root)
        await self.wake_facilitator(
            root,
            f"the members have been idle {int(now - last)} s with no open proposal ({left}); "
            "post a note to them, or plan the next run",
        )

    # ── completion (5.5, 5.13) ────────────────────────────────────────────

    async def _accept_if_passing(self, root: str, events: list[dict[str, Any]], now: float) -> bool:
        """End a free-mode run ``accepted`` when a proposal passes the completion rule
        while the run is live but not running (a budget hold): the endorsement is often
        the last turn, and the hold must not turn it into an expiry (e2e v10, Opus N35).
        Owed turns are dropped with the run. Research mode keeps its check, which needs
        a running run. ``True`` when the run ended."""
        state = sb.run_state(events)
        if state not in sb.LIVE_STATES or state in (sb.STATE_RUNNING, sb.STATE_VERIFYING):
            return False
        if (sb.brief_of(events) or {}).get("style") == sb.STYLE_RESEARCH:
            return False
        pid = sb.passing_proposal(events, now)
        if not pid:
            return False
        return await self.finish(
            root,
            sb.STATE_ACCEPTED,
            f"proposal {pid} passed the completion rule (while the run was {state})",
            proposal=pid,
        )

    async def _completion(self, root: str, events: list[dict[str, Any]], now: float) -> None:
        pid = sb.passing_proposal(events, now)
        if not pid:
            await self._evidence_wakes(root, events, now)
            return
        brief = sb.brief_of(events) or {}
        if brief.get("style") != sb.STYLE_RESEARCH:
            await self.finish(
                root, sb.STATE_ACCEPTED, f"proposal {pid} passed the completion rule", proposal=pid
            )
            return
        used = sb.checks_used(events)
        if used >= int(brief.get("max_checks", sb.DEFAULT_MAX_CHECKS)):
            await self.call(
                root,
                sb.system,
                "unverified",
                proposal=pid,
                reason="no checks left",
                result="unverified",
            )
            audit(root, "unverified", "ok", pid)
            await self._wake_all(
                root, f"proposal {pid} stands unverified: no checks left", exempt=True
            )
            await self.wake_facilitator(root, f"proposal {pid} passed but no checks are left")
            return
        verification = sum(1 for e in events if e.get("kind") == "verifying") + 1
        async with self.lock(root):
            await self.call(
                root,
                sb.system,
                "verifying",
                proposal=pid,
                verification=verification,
                when=lambda ev: sb.run_state(ev) == sb.STATE_RUNNING,
            )
        audit(root, "verifying", "ok", pid)
        await self._open_checker(root, pid, verification)

    async def _open_checker(self, root: str, pid: str, verification: int) -> None:
        events = await self.events(root)
        brief = sb.brief_of(events) or {}
        sid = f"c{sb.checks_used(events) + 1}"
        deadline = self.clock() + int(brief.get("check_limit_min", sb.DEFAULT_CHECK_LIMIT_MIN)) * 60
        await self.call(
            root,
            sb.append,
            sb.plan_slot_event(
                sid, sb.ROLE_CHECKER, sb.KIRO_CREW, verification=verification, proposal=pid
            ),
        )
        await self.call(
            root,
            sb.system,
            "check_open",
            proposal=pid,
            slot=sid,
            verification=verification,
            deadline=deadline,
        )

    async def _verification(self, root: str, events: list[dict[str, Any]], now: float) -> None:
        cur = sb.open_check(events)
        brief = sb.brief_of(events) or {}
        if cur is None:
            return
        # A checker post settles the check.
        for ev in reversed(events):
            if ev.get("kind") == "check" and ev.get("verification") == cur["verification"]:
                await self._check_result(
                    root, cur, str(ev.get("result")), str(ev.get("text", "")), events
                )
                return
        deadline = cur.get("deadline")
        slot_row = sb.slots_of(events).get(str(cur["slot"])) or {}
        state = slot_row.get("state")
        failed = state in (sb.SLOT_FAILED, sb.SLOT_CLOSED)
        timed_out = isinstance(deadline, (int, float)) and now >= deadline
        if failed or timed_out:
            # The checker is closed first: the check is settled, and a next checker
            # opened, only once the old one is gone. A slot not yet bound is closed
            # too, so it is never dispatched later. In flight is the runtime's own
            # record (a dispatch or seed task), not the board's state.
            sid = str(cur["slot"])
            if (root, sid) in self._dispatching or self._retiring(root, sid):
                return  # the task lands first, or _retry_retires owns the close
            if state in (sb.SLOT_PLANNED, sb.SLOT_DISPATCHING):
                # No session to close. A claim that wins the race leaves the move
                # unwritten, and the check waits for the next tick.
                moved = await self.call(
                    root, sb.transition, sid, sb.SLOT_CLOSED, expect=[state], reason="check ended"
                )
                if moved is None:
                    return
            elif not failed and not await self._retire(
                root, sid, str(slot_row.get("session") or ""), [(sb.SLOT_CLOSED, {})]
            ):
                return
            await self.call(
                root,
                sb.system,
                "check_settled",
                proposal=cur["proposal"],
                verification=cur["verification"],
                slot=cur["slot"],
                reason="check limit reached" if timed_out else "checker failed",
            )
            audit(root, "check_timeout", "ok", f"{cur['slot']}")
            events = await self.events(root)
            if sb.checks_used(events) >= int(brief.get("max_checks", sb.DEFAULT_MAX_CHECKS)):
                await self.call(
                    root,
                    sb.system,
                    "unverified",
                    proposal=cur["proposal"],
                    verification=cur["verification"],
                    result="unverified",
                    reason="no checks left",
                )
                await self._wake_all(
                    root, f"proposal {cur['proposal']} stands unverified", exempt=True
                )
                await self.wake_facilitator(root, "no checks are left")
            else:
                await self._open_checker(root, str(cur["proposal"]), int(cur["verification"]))

    async def _check_result(
        self, root: str, cur: dict[str, Any], result: str, text: str, events: list[dict[str, Any]]
    ) -> None:
        slot_row = sb.slots_of(events).get(str(cur["slot"])) or {}
        if (root, str(cur["slot"])) in self._dispatching or self._retiring(root, str(cur["slot"])):
            return  # a seed task lands first, or _retry_retires owns the close
        if slot_row.get("state") in sb.BOUND_SLOT_STATES and not await self._retire(
            root, str(cur["slot"]), str(slot_row.get("session") or ""), [(sb.SLOT_CLOSED, {})]
        ):
            return  # the result is recorded once the checker is closed
        written = await self.call(
            root,
            sb.system,
            "check_result",
            proposal=cur["proposal"],
            verification=cur["verification"],
            slot=cur["slot"],
            result=result,
            text=text,
        )
        at = f" (#{written['seq']})" if isinstance(written, dict) and written.get("seq") else ""
        audit(root, "check_result", "ok", f"{cur['proposal']} {result}")
        if result == "pass":
            await self.finish(
                root,
                sb.STATE_ACCEPTED,
                f"proposal {cur['proposal']} passed its check",
                proposal=str(cur["proposal"]),
                already=True,
            )
        else:
            await self._wake_all(
                root, f"the check of proposal {cur['proposal']} ended: fail{at}", exempt=True
            )
            await self.wake_facilitator(
                root,
                f"the check of proposal {cur['proposal']} failed{at}: read its reason in the "
                "board log or swarm_status section=checks and relay it",
            )

    # ── dispatcher (5.3 step 4, 5.3a) ─────────────────────────────────────

    async def _dispatch_planned(self, root: str, events: list[dict[str, Any]]) -> None:
        slots = sb.slots_of(events)
        now = self.clock()
        for sid, row in slots.items():
            if (root, sid) in self._dispatching or self._retiring(root, sid):
                continue
            if row["state"] == sb.SLOT_PLANNED and now >= self._retry_at.get((root, sid), 0):
                self._dispatching.add((root, sid))
                asyncio.get_event_loop().create_task(self._dispatch_one(root, sid))
            elif row["state"] == sb.SLOT_DISPATCHED and now >= self._retry_at.get((root, sid), 0):
                self._dispatching.add((root, sid))
                asyncio.get_event_loop().create_task(self._seed_one(root, sid))

    async def _dispatch_one(self, root: str, sid: str) -> None:
        try:
            await self._dispatch(root, sid)
        except Exception as exc:
            logger.warning("swarm dispatch of %s/%s failed", root, sid, exc_info=True)
            self._retry_at[(root, sid)] = self.clock() + DISPATCH_RETRY_SECS
            # A claim left in dispatching goes back to planned, so nothing waits on a
            # dispatch that is no longer in flight (a restart did this only at boot).
            # Not while its created session's retirement is outstanding: that
            # retirement replans the slot once the session is gone.
            if self._retiring(root, sid):
                return
            try:
                await self.call(
                    root,
                    sb.transition,
                    sid,
                    sb.SLOT_PLANNED,
                    expect=[sb.SLOT_DISPATCHING],
                    reason=f"dispatch failed: {type(exc).__name__}",
                )
            except Exception:
                logger.warning("swarm: %s/%s left in dispatching", root, sid, exc_info=True)
        finally:
            self._dispatching.discard((root, sid))

    async def _refuse_dispatch(self, root: str, sid: str, reason: str) -> None:
        self._retry_at[(root, sid)] = self.clock() + DISPATCH_RETRY_SECS
        if self.dispatch_refusals.get((root, sid)) != reason:
            self.dispatch_refusals[(root, sid)] = reason
            await self.call(
                root, sb.transition, sid, sb.SLOT_PLANNED, expect=[sb.SLOT_PLANNED], reason=reason
            )
            audit(root, "dispatch_refused", "denied", f"{sid}: {reason}")

    async def _dispatch(self, root: str, sid: str) -> None:
        from kiro_crew.agent_sdk import backend_install

        state = self.state
        fac = state.get_slot(sb.chat_of(root))
        if fac is None:
            await self._refuse_dispatch(
                root, sid, "the facilitator's chat is closed; reopen it to continue"
            )
            return
        backend, why = resolved_backend(state, fac)
        if backend is None or backend not in ACCEPTED_BACKENDS:
            await self._refuse_dispatch(
                root, sid, why or f"backend {backend!r} is not Kiro CLI or KAS"
            )
            return
        try:
            probe = await asyncio.to_thread(backend_install.probe_backend, backend or "kiro")
            from kiro_crew import acp_failover_chain

            if not acp_failover_chain.can_start(probe):
                await self._refuse_dispatch(
                    root, sid, f"backend {backend or 'kiro'} cannot start; no failover"
                )
                return
        except Exception:
            logger.debug("swarm: backend probe failed for %s", backend, exc_info=True)
        if self._start_lock is None:
            self._start_lock = asyncio.Lock()
        async with self._start_lock:
            await self._dispatch_paced(root, sid)

    def _cost_gb(self) -> float:
        if self.member_cost_gb is None:
            self.member_cost_gb = swarm_mode.member_cost_gb()
        return self.member_cost_gb

    async def _dispatch_paced(self, root: str, sid: str) -> None:
        """Open, place and seed one member, one at a time on this host.

        The memory floor is checked with one member's measured cost added, and the
        cost is measured again from the host's free memory once the member's servers
        have had ``member_settle_secs`` to start.
        """
        from kiro_crew.dashboard import session_control as sc

        state = self.state
        fac = state.get_slot(sb.chat_of(root))
        backend, _why = resolved_backend(state, fac)
        hold = await asyncio.to_thread(swarm_mode.member_memory_hold, None, self._cost_gb())
        if hold is not None:
            self.memory_holds[root] = hold
            await self._refuse_dispatch(
                root,
                sid,
                # The live free figure is on Status (memory_holds); the slot's reason
                # stays one text, so a retry writes no new board event.
                f"waiting for memory: host free memory less one member's cost is below the "
                f"{hold['floor_gb']:g} GB floor (agent.swarm_member_memory_floor_gb)",
            )
            return
        self.memory_holds.pop(root, None)
        events = await self.events(root)
        run_agent = (sb.start_event(events) or {}).get("member_agent")
        if swarm_mode.is_member_agent(run_agent):
            # Each start of a run's own member re-copies its stock member's deny
            # profile, so a profile tightened mid-run reaches the members it opens from
            # then on; the run's Block AWS denies are added back each time (B3).
            from kiro_crew.agent_materialization import swarm_agents

            try:
                await asyncio.to_thread(
                    functools.partial(
                        swarm_agents.mirror_run_deny_profile,
                        str(run_agent),
                        block_aws=bool((sb.brief_of(events) or {}).get("block_aws")),
                    )
                )
            except (OSError, ValueError):
                await self._refuse_dispatch(
                    root, sid, "the run's deny profile could not be copied; check the profiles"
                )
                return
        brief = sb.brief_of(events) or {}
        row = sb.slots_of(events).get(sid) or {}
        attempt = uuid.uuid4().hex[:8]
        # The run's model (or the member's roster entry); "" = the gateway default.
        try:
            model = sb.parse_brief(brief).model_for(sid, str(row.get("role") or sb.ROLE_MEMBER))
        except sb.SwarmError:
            model = ""
        run = sb.run_of(root)
        title = (
            f"swarm {sb.chat_of(root)[-6:]} {'' if run == 1 else f'run {run} '}{sid} "
            f"attempt {row.get('attempts', 0) + 1}"
        )
        async with self.lock(root):
            claimed = await self.call(
                root,
                sb.transition,
                sid,
                sb.SLOT_DISPATCHING,
                expect=[sb.SLOT_PLANNED],
                attempt=attempt,
                title=title,
                reason="",
                model=model,
            )
        if claimed is None:
            return
        run_agent = (sb.start_event(events) or {}).get("member_agent")
        agent = (
            (run_agent if swarm_mode.is_member_agent(run_agent) else "")
            or swarm_mode.SWARM_MEMBER_OPEN_AGENT
            if brief.get("tools") == sb.TOOLS_OPEN and row.get("role") == sb.ROLE_MEMBER
            else swarm_mode.SWARM_MEMBER_READ_AGENT
        )
        withheld: frozenset[str] = frozenset()
        if brief.get("memory", sb.MEMORY_NONE) == sb.MEMORY_NONE:
            from kiro_crew import session_context_scope

            withheld = session_context_scope.withheld_from(
                {"include_memory": False, "include_lessons": False}
            )
        # Read before the session exists: its eager spawn starts the member's servers.
        free_before = await asyncio.to_thread(swarm_mode.host_free_gb)
        # Its first spawn happens inside create_session, before the board names it:
        # the sandbox finds it by its title (``swarm_sandbox``), so even that spawn
        # runs with the member's masks (handoff D3).
        from kiro_crew import swarm_sandbox

        start_ev = sb.start_event(events) or {}
        swarm_sandbox.expect_member(
            title,
            swarm_sandbox.MemberPlace(
                files=str(start_ev.get("files") or ""),
                slot=sid,
                inputs=tuple(brief.get("inputs") or ()),
                block_aws=bool(brief.get("block_aws")),
            ),
        )
        try:
            await sc.prewarm_enabled_check()
            created = await sc.create_session(
                state,
                caller_session_key=sb.chat_of(root),
                title=title,
                agent=agent,
                agent_kind="template",
                backend=backend,
                context_withheld=withheld,
                model=model,
                swarm_member_open=True,
            )
        except sc.SessionControlError as exc:
            swarm_sandbox.forget_member(title)
            await self.call(
                root,
                sb.transition,
                sid,
                sb.SLOT_PLANNED,
                expect=[sb.SLOT_DISPATCHING],
                reason=f"{exc.code}: {exc.message}",
            )
            self._retry_at[(root, sid)] = self.clock() + DISPATCH_RETRY_SECS
            audit(root, "dispatch_refused", "denied", f"{sid}: {exc.code}")
            return
        key = str((created or {}).get("target") or "")
        if not key:
            await self.call(
                root,
                sb.transition,
                sid,
                sb.SLOT_PLANNED,
                expect=[sb.SLOT_DISPATCHING],
                reason="create_session returned no session",
            )
            return
        # The session exists from here: a slot that does not record it closes it, so
        # no replan or retry leaves a live session the board does not name.
        try:
            moved = await self.call(
                root,
                sb.transition,
                sid,
                sb.SLOT_DISPATCHED,
                expect=[sb.SLOT_DISPATCHING],
                session=key,
                attempt=attempt,
            )
        except Exception:
            if await self._close_unrecorded(root, sid, key, replan=True):
                # The write landed (a refresh after it failed): the tick seeds it.
                swarm_mode.invalidate_daily(root)
                audit(root, "dispatched", "ok", f"{sid} -> {key} by swarm dispatcher")
                return
            raise
        if moved is None:  # the slot moved on (closed at its check limit, say)
            await self._close_unrecorded(root, sid, key, replan=False)
            return
        self.dispatch_refusals.pop((root, sid), None)
        swarm_mode.invalidate_daily(root)
        audit(root, "dispatched", "ok", f"{sid} -> {key} by swarm dispatcher")
        try:
            placed = await self._place(root, sid, key)
        finally:
            swarm_sandbox.forget_member(title)
        if not placed:
            return
        rec = swarm_hold.record(root)
        if rec and rec.get("reasons"):
            await asyncio.to_thread(swarm_hold.set_members, root, [key])
        await self._seed(root, sid)
        if agent == swarm_mode.SWARM_MEMBER_READ_AGENT:
            return  # no person servers start with it: nothing to wait for or measure
        if self.member_settle_secs > 0:
            await asyncio.sleep(self.member_settle_secs)
        free_after = await asyncio.to_thread(swarm_mode.host_free_gb)
        if free_before >= 0 and free_after >= 0:
            measured = max(0.0, free_before - free_after)
            cost = self._cost_gb()
            # A weighted mean, never below the setting: a start whose servers were still
            # loading, or a run with fewer servers, measures low, and must not let the
            # next member that mounts more through on a smaller reservation.
            self.member_cost_gb = max(swarm_mode.member_cost_gb(), 0.7 * cost + 0.3 * measured)

    async def _close_unrecorded(self, root: str, sid: str, key: str, *, replan: bool) -> bool:
        """Retire session *key*, which *sid*'s dispatch created, unless the board names it.

        ``True`` when the board does name it (the ``dispatched`` write landed and only
        what followed failed): nothing is closed. Otherwise the close goes through
        :meth:`_retire`, so a failed close stays a recorded, retried retirement and
        the slot is not dispatched again until it is gone; *replan* then moves the
        slot back to planned. A board that cannot be read raises.
        """
        try:
            events = await asyncio.to_thread(sb.read_events, root)
        except Exception:
            events = None  # unreadable: the session is ours and unnamed as far as we know
        if events is not None and (
            str((sb.slots_of(events).get(sid) or {}).get("session") or "") == key
        ):
            return True
        # Close first: the session is ours and no board names it. Then record.
        if await self._close_session(root, key):
            audit(root, "dispatch_unrecorded", "ok", f"{sid} -> {key}")
            if replan:
                await self._replan_unrecorded(root, sid)
            return False
        # The close failed: record it as a retirement (durable, a restart finishes it).
        # If the board cannot take that either, keep it in memory; the tick retries the
        # close, the slot is not dispatched meanwhile, and a restart's sweep closes it.
        moves: list[tuple[str, dict[str, Any]]] = (
            [
                (
                    sb.SLOT_PLANNED,
                    {"expect": [sb.SLOT_DISPATCHING], "reason": "dispatch not recorded"},
                )
            ]
            if replan
            else []
        )
        try:
            closed = await self._retire(root, sid, key, moves)
        except Exception:
            logger.warning("swarm: %s/%s retirement not recorded", root, sid, exc_info=True)
            self._unrecorded[(root, sid)] = key
            closed = False
        audit(root, "dispatch_unrecorded", "ok" if closed else "retrying", f"{sid} -> {key}")
        return False

    async def _place(self, root: str, sid: str, key: str) -> bool:
        """Make *sid*'s folders and start session *key* in its own folder.

        A run with folders needs both before its seed: the member's write scope is
        relative to its working directory. On failure the session is closed and the
        slot goes back to planned, so no member runs from the wrong directory.
        """
        start = sb.start_event(await self.events(root)) or {}
        if not start.get("files"):
            return True
        mine, _shared = await self._member_files(root, sid)
        ok = bool(mine) and await self._set_member_cwd(key, mine)
        if ok:
            self._place_failures.pop((root, sid), None)
            return True
        n = self._place_failures.get((root, sid), 0) + 1
        self._place_failures[(root, sid)] = n
        if n < SEED_ATTEMPTS:
            moves = [
                (
                    sb.SLOT_PLANNED,
                    {
                        "expect": [sb.SLOT_DISPATCHED],
                        "reason": f"its folder could not be set up (attempt {n}); trying again",
                    },
                )
            ]
        else:
            self._place_failures.pop((root, sid), None)
            moves = [
                (
                    sb.SLOT_FAILED,
                    {
                        "expect": [sb.SLOT_DISPATCHED],
                        "reason": f"its folder could not be set up after {n} attempts",
                    },
                )
            ]
        await self._retire(root, sid, key, moves)
        self._retry_at[(root, sid)] = self.clock() + DISPATCH_RETRY_SECS
        audit(root, "dispatch_refused", "denied", f"{sid}: folder not set (attempt {n})")
        return False

    async def _member_files(self, root: str, sid: str) -> tuple[str, str]:
        """``(own folder, shared folder)`` of *sid* in run *root*, made if needed."""
        from kiro_crew import swarm_files

        start = sb.start_event(await self.events(root)) or {}
        files = start.get("files")
        if not isinstance(files, str) or not files:
            return "", ""
        try:
            mine, shared = await asyncio.to_thread(swarm_files.ensure_member, files, sid)
        except (OSError, ValueError):
            logger.warning("swarm: folders for %s in %s not made", sid, root, exc_info=True)
            return "", ""
        return str(mine), str(shared)

    async def _set_member_cwd(self, key: str, path: str) -> bool:
        """Start member *key*'s chat in its own folder (its project directory); ``True`` when set."""
        from kiro_crew.dashboard.session_directive_apply import _set_project

        slot = self.state.get_slot(key)
        if slot is None:
            return False
        try:
            said = await _set_project(self.state, slot, {"project": path})
        except Exception:
            logger.warning("swarm: %s not moved to %s", key, path, exc_info=True)
            return False
        if str(said).startswith("Error"):
            logger.warning("swarm: %s not moved to %s: %s", key, path, said)
            return False
        return True

    async def rename_member_chat(self, root: str, key: str, name: str) -> None:
        """Title member *key*'s chat with the name it chose."""
        from kiro_crew.dashboard.chat_title_explicit import apply_manual_title

        slot = self.state.get_slot(key)
        if slot is None:
            return
        run = sb.run_of(root)
        title = f"{name} · swarm {sb.chat_of(root)[-6:]}" + (f" run {run}" if run > 1 else "")
        try:
            await apply_manual_title(
                self.state, slot, title, route="swarm.name", caller="swarm", origin="agent"
            )
        except Exception:
            logger.debug("swarm: title of %s not set", key, exc_info=True)

    async def _seed_one(self, root: str, sid: str) -> None:
        """Seed a slot found dispatched (a retry, or one a restart left between dispatch
        and placement): it is placed in its folder first, as a fresh dispatch is."""
        try:
            row = sb.slots_of(await self.events(root)).get(sid) or {}
            key = str(row.get("session") or "")
            if key and row.get("state") == sb.SLOT_DISPATCHED:
                if not await self._place(root, sid, key):
                    return
            await self._seed(root, sid)
        finally:
            self._dispatching.discard((root, sid))

    async def _seed(self, root: str, sid: str) -> None:
        events = await self.events(root)
        row = sb.slots_of(events).get(sid) or {}
        key = row.get("session") or ""
        if row.get("state") != sb.SLOT_DISPATCHED or not key:
            return
        brief = sb.brief_of(events) or {}
        if row.get("role") == sb.ROLE_CHECKER:
            text = sb.checker_prompt(
                events,
                str(row.get("proposal") or (sb.open_check(events) or {}).get("proposal")),
                sid,
                int(row.get("verification") or 1),
            )
        else:
            mine, shared = await self._member_files(root, sid)
            text = sb.member_prompt(
                brief,
                sid,
                scratch=mine,
                shared=shared,
                read_only=brief.get("tools") != sb.TOOLS_OPEN,
                board=sbv.board_paths(events),
            )
            if row.get("name"):
                # A replacement keeps its slot's name: say it, so its first read uses it.
                text += (
                    f"\n\nYou replace a member of this run, and keep its name: call "
                    f"swarm_read with name={row['name']}."
                )
        async with self.lock(root):
            moved = await self.call(
                root, sb.transition, sid, sb.SLOT_SEEDING, expect=[sb.SLOT_DISPATCHED]
            )
        if moved is None:
            return
        if not await self._deliver(root, key, text, seed=True):
            await self._seed_failed(root, sid, key, row)
            return
        self._seed_failures.pop((root, sid), None)
        await self.call(root, sb.transition, sid, sb.SLOT_SEEDED, expect=[sb.SLOT_SEEDING])
        if row.get("role") == sb.ROLE_CHECKER:
            # A checker never joins or votes; its attempt is current once seeded.
            pass

    async def _seed_failed(self, root: str, sid: str, key: str, row: dict[str, Any]) -> None:
        """A seed that did not reach *key*: retry it, then close and replace the member."""
        n = self._seed_failures.get((root, sid), 0) + 1
        self._seed_failures[(root, sid)] = n
        if n < SEED_ATTEMPTS and self.state.get_slot(key) is not None:
            await self.call(
                root,
                sb.transition,
                sid,
                sb.SLOT_DISPATCHED,
                expect=[sb.SLOT_SEEDING],
                session=key,
                attempt=row.get("attempt", ""),
                reason=f"seed not delivered (attempt {n}); trying again",
            )
            self._retry_at[(root, sid)] = self.clock() + DISPATCH_RETRY_SECS
            return
        self._seed_failures.pop((root, sid), None)
        reason = f"its seed was not delivered after {n} attempts"
        moves: list[tuple[str, dict[str, Any]]] = [
            (sb.SLOT_FAILED, {"expect": [sb.SLOT_SEEDING], "reason": reason})
        ]
        if row.get("role") == sb.ROLE_MEMBER and not row.get("replaced"):
            moves.append(
                (sb.SLOT_PLANNED, {"replacement": True, "reason": f"replacing a member: {reason}"})
            )
        if await self._retire(root, sid, key, moves):
            audit(root, "member_failed", "ok", f"{sid}: {reason}")

    async def _retire(
        self, root: str, sid: str, key: str, moves: list[tuple[str, dict[str, Any]]]
    ) -> bool:
        """Close *key*, then make *moves* (``(to, transition kwargs)``) on slot *sid*.

        The intent is written to the board first (a ``retire`` event naming the
        session and the moves), so a restart after the close finishes the retirement
        (``reconcile_boot``). When the close fails no slot move is written: the slot
        stays bound to the live session, and the tick tries the close and the moves
        again (``_retry_retires``). A ``retired`` event closes the intent.
        """
        if (root, sid) not in self._retire_pending:
            await self.call(
                root,
                sb.system,
                "retire",
                slot=sid,
                session=key,
                moves=[[to, kw] for to, kw in moves],
                when=lambda ev: sid not in sb.pending_retirements(ev),
            )
        self._retire_pending[(root, sid)] = (key, moves)
        if not await self._close_session(root, key):
            return False
        for to, kw in moves:
            await self.call(root, sb.transition, sid, to, **kw)
        await self.call(root, sb.system, "retired", slot=sid, session=key)
        self._retire_pending.pop((root, sid), None)
        return True

    async def _retry_retires(self) -> None:
        for (root, sid), (key, moves) in list(self._retire_pending.items()):
            if self.clock() < self._close_retry_at.get(key, 0.0):
                continue
            await self._retire(root, sid, key, moves)

    def _retiring(self, root: str, sid: str) -> bool:
        return (root, sid) in self._retire_pending or (root, sid) in self._unrecorded

    async def _retry_unrecorded(self) -> None:
        """Close each session in :attr:`_unrecorded` again; once gone, replan its slot."""
        for (root, sid), key in list(self._unrecorded.items()):
            if self.clock() < self._close_retry_at.get(key, 0.0):
                continue
            if not await self._close_session(root, key):
                continue
            self._unrecorded.pop((root, sid), None)
            await self._replan_unrecorded(root, sid)

    async def _replan_unrecorded(self, root: str, sid: str) -> None:
        """Move *sid* from dispatching back to planned; a board that fails leaves it to
        ``reconcile_boot``, which replans a dispatching slot (its session is closed)."""
        try:
            await self.call(
                root,
                sb.transition,
                sid,
                sb.SLOT_PLANNED,
                expect=[sb.SLOT_DISPATCHING],
                reason="dispatch not recorded",
            )
        except Exception:
            logger.warning("swarm: %s/%s replan after a lost dispatch failed", root, sid)

    async def _heartbeat(self, *, force: bool = False) -> None:
        """Touch the host's swarm heartbeat, so a restart can tell how long it was down."""
        now = self.clock()
        if not force and now - self._heartbeat_at < HEARTBEAT_EVERY_SECS:
            return
        self._heartbeat_at = now
        try:
            await asyncio.to_thread(sb.touch_heartbeat, now)
        except OSError:
            logger.debug("swarm: heartbeat not written", exc_info=True)
        await self._remirror_run_profiles()

    async def _remirror_run_profiles(self) -> None:
        """Re-copy each live run's own member profile from its stock member.

        The gate reads the profile at each call, so a profile tightened mid-run reaches
        the run's members within one heartbeat. The base is the stock member the run
        spec came from (open or read-only) and a run with Block AWS access keeps its
        AWS denies (B3, smoke on a256c83). A copy that cannot be written is logged.
        """
        from kiro_crew.agent_materialization import swarm_agents

        agents: dict[str, bool] = {}
        for _sig, events in list(self._events.values()):
            if sb.run_state(events) in sb.LIVE_STATES:
                agent = (sb.start_event(events) or {}).get("member_agent")
                if swarm_mode.is_member_agent(agent):
                    block = bool((sb.brief_of(events) or {}).get("block_aws"))
                    agents[str(agent)] = agents.get(str(agent), False) or block
        for agent, block in sorted(agents.items()):
            try:
                await asyncio.to_thread(
                    functools.partial(
                        swarm_agents.mirror_run_deny_profile, agent, block_aws=block
                    )
                )
            except (OSError, ValueError):
                logger.warning("swarm: deny profile for %s not re-copied", agent, exc_info=True)

    async def _record_downtime(self) -> None:
        """Give every live run back the time the gateway was down (active-time limit)."""
        last = await asyncio.to_thread(sb.last_heartbeat)
        now = self.clock()
        if last is None or now - last < DOWNTIME_MIN_SECS:
            return
        for root in sorted(self._roots):
            try:
                events = await self.events(root)
            except sb.BoardCorrupt:
                continue
            if sb.run_state(events, last) not in sb.LIVE_STATES:
                continue
            began = float((sb.start_event(events) or {}).get("at") or last)
            secs = round(now - max(last, began), 1)
            if secs < DOWNTIME_MIN_SECS:
                continue
            await self.call(
                root, sb.system, "downtime", secs=secs, down_from=max(last, began), down_to=now
            )
            audit(root, "downtime", "ok", f"{secs:g}s added to the time limit")
            await self._write_manifest(root)

    async def _write_manifest(self, root: str) -> None:
        """Write the run's ``run.json`` and the chat's run index (best effort)."""
        try:
            events = await self.events(root)
            await asyncio.to_thread(sb.write_manifest, root, events)
            await asyncio.to_thread(write_run_index, root, events)
        except Exception:
            logger.debug("swarm: manifest of %s not written", root, exc_info=True)

    async def reconcile_boot(self) -> None:
        """Settle every slot from the board alone after a restart (5.3 step 4)."""
        await self._record_downtime()
        await self._heartbeat(force=True)
        for root in sorted(self._roots):
            try:
                events = await self.events(root)
            except sb.BoardCorrupt:
                await self._orphans(root, corrupt=True)
                continue
            state = sb.run_state(events)
            if state in sb.TERMINAL_STATES:
                await self._end_cleanup(root, events)
                continue
            # A retirement a restart cut between its close and its moves: finish it.
            pending = sb.pending_retirements(events)
            for sid, rec in pending.items():
                self._retire_pending[(root, sid)] = (rec["session"], rec["moves"])
                await self._retire(root, sid, rec["session"], rec["moves"])
            for sid, row in sb.slots_of(events).items():
                if sid in pending:
                    continue
                if row["state"] == sb.SLOT_DISPATCHING:
                    await self.call(
                        root,
                        sb.transition,
                        sid,
                        sb.SLOT_PLANNED,
                        interrupted={"attempt": row["attempt"], "title": row.get("title", "")},
                        reason="interrupted by a restart",
                    )
                    audit(root, "dispatch_interrupted", "ok", f"{sid} {row.get('title', '')}")
                elif row["state"] == sb.SLOT_SEEDING:
                    moves: list[tuple[str, dict[str, Any]]]
                    if row["replaced"]:
                        moves = [(sb.SLOT_FAILED, {"reason": "seed interrupted; replacement used"})]
                    else:
                        moves = [
                            (
                                sb.SLOT_PLANNED,
                                {"replacement": True, "reason": "seed interrupted by a restart"},
                            )
                        ]
                    await self._retire(root, sid, row["session"], moves)
            # Boot debts: no valid snapshot survives a restart, so settle each with one wake.
            debts = swarm_hold.record(root)
            if debts and not debts.get("reasons"):
                for owed in list(debts.get("owed") or []):
                    member = str(owed.get("member") or "")
                    await asyncio.to_thread(swarm_hold.paid, root, member)
                    self._queue_wake(member, "your turn was interrupted by a restart", True)
            # A restart may have cut a member's turn with nothing left to wake it: give
            # each joined member of a live, unheld run one exempt wake.
            if state in sb.LIVE_STATES and not (debts and debts.get("reasons")):
                owed_keys = {str(o.get("member") or "") for o in (debts or {}).get("owed") or []}
                for row in sb.slots_of(events).values():
                    key = row.get("session") or ""
                    if row["state"] == sb.SLOT_JOINED and key and key not in owed_keys:
                        self._queue_wake(key, "the gateway restarted; read the board", True)
            if root in self.budgets:
                self.budgets[root].in_flight.clear()
        await self._sweep_unnamed()
        await self._restore_postures()

    async def _restore_postures(self) -> None:
        """Give a Swarm mode chat whose live run started under Trust its Trust back.

        After a gateway restart (any kind) a run's members would otherwise wait on
        approval cards nobody watches. The write is the restart keeper's own
        (``chat_trust_restart._restore_kept``, the picker's writes, audited): the
        policy ceiling, a pick since boot and an app chat refuse it as they do any
        kept mode. YOLO is app-wide and is never turned back on here; the panel
        says the chat lost it (``posture_lost``).
        """
        from kiro_crew.dashboard import chat_trust_restart as ctr

        done: set[str] = set()
        for root in sorted(self._roots):
            try:
                events = await self.events(root)
            except sb.BoardCorrupt:
                continue
            chat = sb.chat_of(root)
            start = sb.start_event(events) or {}
            if chat in done or sb.run_state(events) not in sb.LIVE_STATES:
                continue
            if start.get("posture") != "trust":
                continue
            slot = self.state.get_slot(chat)
            if slot is None or getattr(slot, "_trust", False) is True:
                continue
            done.add(chat)
            try:
                from kiro_crew.dashboard.chat_utils_slots import effective_session_key

                entry = ctr.HeldMode(
                    key=chat, mode="trust", session=effective_session_key(slot), keep=True
                )
                if ctr._restore_kept(self.state, slot, entry):
                    await ctr._post(self.state, slot, entry, kept=True)
                    audit(root, "posture_restored", "ok", "trust")
            except Exception:
                logger.warning("swarm: Trust not restored on %s", chat, exc_info=True)

    async def _sweep_unnamed(self) -> None:
        """Close each member session a chat created that none of its boards names: a
        dispatch a restart cut before it could record its session or its retirement.
        A chat with a board that cannot be read is left alone (nothing to compare)."""
        chats = {sb.chat_of(r) for r in self._roots}
        for chat in sorted(chats):
            stamped = set(swarm_mode.member_keys_of_root(self.state, chat))
            if not stamped:
                continue

            def _named(chat: str = chat) -> set[str] | None:
                named: set[str] = set()
                for key in sb.board_keys(chat):
                    try:
                        events = sb.read_events(key)
                    except sb.SwarmError:
                        return None
                    named |= {
                        str(r["session"]) for r in sb.slots_of(events).values() if r["session"]
                    }
                    named |= {
                        str(rec["session"]) for rec in sb.pending_retirements(events).values()
                    }
                return named

            named = await asyncio.to_thread(_named)
            if named is None:
                continue
            for key in sorted(stamped - named):
                closed = await self._close_session(chat, key)
                audit(chat, "unnamed_member_closed", "ok" if closed else "retrying", key)

    # ── members ────────────────────────────────────────────────────────────

    async def _watch_members(self, root: str, events: list[dict[str, Any]]) -> None:
        """A bound member whose session closed, or whose seed turn ended in an error
        before it joined, is ``failed`` and replaced once (5.3 step 4)."""
        for sid, row in sb.slots_of(events).items():
            if row["state"] not in sb.BOUND_SLOT_STATES or not row["session"]:
                continue
            live = self.state.get_slot(row["session"])
            if live is not None and row["state"] == sb.SLOT_SEEDED and _turn_errored(live):
                if swarm_hold.holds_key(row["session"]):
                    continue  # a held run stops turns on purpose; Resume or a raise owes them
                if self._retiring(root, sid):
                    continue
                reason = "its seed turn ended in an error before it joined"
                moves: list[tuple[str, dict[str, Any]]] = [(sb.SLOT_FAILED, {"reason": reason})]
                if not (row["role"] == sb.ROLE_CHECKER or row["replaced"]):
                    moves.append(
                        (
                            sb.SLOT_PLANNED,
                            {"replacement": True, "reason": f"replacing a member: {reason}"},
                        )
                    )
                if await self._retire(root, sid, row["session"], moves):
                    audit(root, "member_failed", "ok", f"{sid}: {reason}")
                continue
            if live is not None:
                continue
            if row["role"] == sb.ROLE_CHECKER:
                await self.call(
                    root, sb.transition, sid, sb.SLOT_FAILED, reason="checker session closed"
                )
                continue
            if row["replaced"]:
                await self.call(
                    root,
                    sb.transition,
                    sid,
                    sb.SLOT_FAILED,
                    reason="session closed; replacement used",
                )
            else:
                await self.call(root, sb.transition, sid, sb.SLOT_FAILED, reason="session closed")
                await self.call(
                    root,
                    sb.transition,
                    sid,
                    sb.SLOT_PLANNED,
                    replacement=True,
                    reason="replacing a closed session",
                )
            audit(root, "member_failed", "ok", sid)

    async def recruit(self, root: str, recruit_seq: int, by: str) -> dict[str, Any]:
        """Admit or refuse one recruit (5.3 step 6; research mode: the person's button)."""
        async with self.lock(root):
            events = await self.events(root)
            brief = sb.brief_of(events) or {}
            planned = [s for s in sb.slots_of(events).values() if s["role"] == sb.ROLE_MEMBER]
            decided = next(
                (
                    r["outcome"]
                    for r in sb.board_view(events, self.clock()).get("recruits") or []
                    if r["seq"] == recruit_seq and r["outcome"]
                ),
                "",
            )
            if decided:
                # One decision per request: a second press (or a second tab) adds
                # nothing and leaves the first outcome on the record.
                return {"ok": False, "code": "already_decided", "reason": f"already {decided}"}
            reason = ""
            if len(planned) >= int(brief.get("member_cap", sb.DEFAULT_MEMBER_CAP)):
                reason = "the run has planned member_cap slots"
            elif sb.budget_of(events) is None:
                reason = "the brief has no budget, so no member is added after Start"
            else:
                ledger = self.budgets.get(root)
                if ledger is not None:
                    running = sum(1 for k in ledger.in_flight if k != sb.chat_of(root))
                    start = sb.start_event(events) or {}
                    if not sb.admits(
                        budget=float(sb.budget_of(events) or 0),
                        settled=ledger.settled,
                        in_flight=ledger.in_flight.values(),
                        reserve=ledger.reserve(),
                        running=running,
                        allowance_unspent=max(
                            0.0, float(start.get("allowance") or 0) - ledger.facilitator_spent_after
                        ),
                    ):
                        reason = "the budget admission rule refuses one more running turn"
            if reason:
                await self.call(
                    root,
                    sb.system,
                    "recruit_outcome",
                    recruit=recruit_seq,
                    outcome=f"refused: {reason}",
                )
                audit(root, "recruit_refused", "denied", reason)
                return {"ok": False, "reason": reason}
            sid = f"m{len(planned) + 1}"
            await self.call(root, sb.append, sb.plan_slot_event(sid, sb.ROLE_MEMBER, by))
            await self.call(
                root,
                sb.system,
                "recruit_outcome",
                recruit=recruit_seq,
                outcome="added",
                added_slot=sid,
            )
        audit(root, "recruit_added", "ok", f"{sid} by {by}")
        return {"ok": True, "slot": sid}

    # ── wakes (5.6) ────────────────────────────────────────────────────────

    def _queue_wake(self, key: str, reason: str, exempt: bool) -> None:
        self._wake_pending.setdefault(key, []).append((reason, exempt))

    async def after_write(
        self, root: str, written: dict[str, Any], events: list[dict[str, Any]]
    ) -> None:
        """Queue the wakes one board write causes; wake the facilitator on an ask."""
        slots = sb.slots_of(events)
        idle_authors: set[str] = set()
        if written.get("kind") in ("cite_read", "endorse"):
            # A read or an endorsement of an author's own proposal, or a post about it,
            # gives that author nothing to do (e2e v9, Opus N31).
            idle_authors = self.authors_without_work(events, self.clock())
        own = (
            {
                str(r["by"])
                for pid, r in sb.evaluate_proposals(events, self.clock()).items()
                if pid == written.get("proposal")
            }
            if idle_authors
            else set()
        )
        for sid, (why, exempt) in sb.wake_targets(events, written).items():
            if sid in idle_authors and sid in own and written.get("who") != sid:
                continue
            key = slots.get(sid, {}).get("session")
            if key:
                self._queue_wake(key, why, exempt)
        if written.get("kind") == "ask":
            await self.wake_facilitator(
                root,
                f"member {written.get('who')} asks the person a question (#{written.get('seq')})",
            )
        await self._flush_wakes(root)
        if written.get("kind") in ("endorse", "cite_read"):
            # The write that passes a proposal ends the run at once, whatever a budget
            # hold the same turn brought (e2e v10, Opus N35).
            now = self.clock()
            if sb.run_state(events) == sb.STATE_RUNNING:
                if sb.passing_proposal(events, now):
                    await self._completion(root, events, now)
            else:
                await self._accept_if_passing(root, events, now)

    async def _wake_all(self, root: str, reason: str, *, exempt: bool) -> None:
        events = await self.events(root)
        for row in sb.slots_of(events).values():
            # Seeded members too: one stopped during its seed has not joined yet.
            if (
                row["role"] == sb.ROLE_MEMBER
                and row["state"] in (sb.SLOT_SEEDED, sb.SLOT_JOINED)
                and row["session"]
            ):
                self._queue_wake(row["session"], reason, exempt)
        await self._flush_wakes(root)

    async def _flush_wakes(self, root: str) -> None:
        """Deliver each pending wake of run *root* that its pacing allows.

        A wake waits for the 60 s gap after the session's last wake, and a wake caused
        only by non-exempt reasons also waits while the session has had
        :data:`WAKE_MAX_PER_HOUR` such wakes in the last hour. Past the cap the reasons
        stay pending and go out with the next wake that may be sent (an exempt one, or
        the first non-exempt one once the hour frees a place): no reason is deleted
        (handoff Q4, run 4: 23 of p2's 24 wakes were deleted here).
        """
        now = self.clock()
        await self._publish_board(root)
        for key in [k for k in self._wake_pending if self.index.get(k) == root]:
            pending = self._wake_pending.get(key) or []
            if not pending:
                continue
            sent = [t for t in self._wake_sent.get(key, []) if now - t < 3600]
            capped = [t for t in self._wake_capped.get(key, []) if now - t < 3600]
            self._wake_sent[key] = sent
            self._wake_capped[key] = capped
            exempt = any(p[1] for p in pending)
            if not exempt:
                if sent and now - sent[-1] < WAKE_MIN_GAP_SECS:
                    continue
                if len(capped) >= WAKE_MAX_PER_HOUR:
                    fresh = [p for p in pending if len(p) < 3]
                    if fresh:
                        self.wakes_deferred[root] = self.wakes_deferred.get(root, 0) + len(fresh)
                        self._wake_pending[key] = [
                            (p[0], p[1], True) if len(p) < 3 else p for p in pending
                        ]
                    continue
            reasons = [p[0] for p in pending]
            self._wake_pending.pop(key, None)
            if swarm_hold.holds_key(key):
                for r in reasons:
                    await asyncio.to_thread(swarm_hold.add_pending, root, key, r)
                continue
            sent.append(now)
            if not exempt:
                capped.append(now)
            await self._deliver(root, key, wake_text(reasons, self.board_paths.get(root, "")))

    async def _publish_board(self, root: str) -> None:
        """Make run *root*'s board log copy and state file current before a wake goes out.

        ``sb.append`` publishes both under the board lock; this re-checks them (and
        repairs a copy a member changed) so a wake never points at a line the copy lacks.
        """
        try:
            path = await asyncio.to_thread(sbv.publish_board, root, self.clock())
        except Exception:
            logger.warning("swarm: board copy of %s not published", root, exc_info=True)
            return
        if path:
            self.board_paths[root] = path

    async def wake_facilitator(self, root: str, reason: str, *, urgent: bool = False) -> None:
        """Wake the orchestrator about run *root*, at most once per ``WAKE_MIN_GAP_SECS``.

        Reasons inside the gap are coalesced into the next wake (``_flush_facilitator``),
        so sixty members asking at once cost the orchestrator one turn, not sixty. An
        *urgent* wake (a run's end) goes at once, carrying whatever was waiting.
        """
        run = sb.run_of(root)
        chat = sb.chat_of(root)
        pending = self._fac_pending.setdefault(chat, [])
        line = f"run {run}: {reason}"
        if line not in pending:
            pending.append(line)
        now = self.clock()
        if not urgent and now - self._fac_wake_at.get(chat, 0.0) < WAKE_MIN_GAP_SECS:
            return
        await self._flush_facilitator(chat)

    async def wake_orchestrator(self, chat: str, reason: str, *, urgent: bool = False) -> None:
        """Wake Swarm mode chat *chat*'s orchestrator about the chat itself (its workers,
        its goal), not one run: coalesced with run wakes like :meth:`wake_facilitator`."""
        pending = self._fac_pending.setdefault(chat, [])
        if reason not in pending:
            pending.append(reason)
        if not urgent and self.clock() - self._fac_wake_at.get(chat, 0.0) < WAKE_MIN_GAP_SECS:
            return
        await self._flush_facilitator(chat)

    def watch_ledger(self, chat: str) -> None:
        """Watch Swarm mode chat *chat*'s work ledger: every worker report of done,
        question or blocked, and every item closed, wakes its orchestrator
        (``_ledger_tick``; e2e v6, GPT M2)."""
        self._ledger_watch.add(chat)

    async def _ledger_tick(self) -> None:
        if self.clock() - self._ledger_read_at < SETTLE_EVERY_SECS:
            return
        self._ledger_read_at = self.clock()
        from kiro_crew import session_ledger
        from kiro_crew.dashboard.handlers import work_ledger as ledger_routes

        for chat in sorted(self._ledger_watch):
            key = session_ledger.ledger_key(chat)
            try:
                items = await asyncio.to_thread(
                    lambda: (
                        list(ledger_routes.list_own_items(key))
                        if ledger_routes.has_own_ledger(key)
                        else []
                    )
                )
            except Exception:
                logger.debug("swarm: ledger of %s not read", chat, exc_info=True)
                continue
            for it in items:
                await self._ledger_item_seen(chat, it)

    async def _ledger_item_seen(self, chat: str, it: Any) -> None:
        item_id = str(getattr(it, "item_id", "") or "")
        if not item_id:
            return
        state = str(getattr(it, "state", "") or "")
        status = str(getattr(it, "status", "") or "")
        reported = str(getattr(it, "last_report_at", "") or "")
        sig = (state, status, reported)
        mark = (chat, item_id)
        before = self._ledger_seen.get(mark)
        self._ledger_seen[mark] = sig
        try:
            if await self._plan_item(chat, it, before, sig):
                return
        except Exception:
            logger.warning("swarm: plan step of %s not updated", item_id, exc_info=True)
        if before is None or before == sig:
            return
        title = " ".join(str(getattr(it, "title", "") or "").split())[:120]
        if state != before[0] and state in ("accepted", "rejected", "abandoned"):
            await self.wake_orchestrator(
                chat,
                f"worker item {item_id} ({title}) is {state}: continue with the next step "
                "of your plan (swarm_status shows it)",
                urgent=True,
            )
        elif status in ("done", "question", "blocked") and (status, reported) != before[1:]:
            summary = " ".join(str(getattr(it, "summary", "") or "").split())[:200]
            await self.wake_orchestrator(
                chat,
                f"worker item {item_id} ({title}) reported {status}: {summary}",
                urgent=True,
            )

    def on_worker_report(self, conductor_key: str, item: Any, worker: str) -> None:
        """A worker's ``work_report`` just recorded on *conductor_key*'s ledger: seen
        now, not at the next ledger poll, so a ``question`` answered seconds later is
        still handled (internal b62cbe3, F2). Only a watched Swarm mode chat's ledger;
        every other report returns at once."""
        from kiro_crew import session_ledger

        chat = next(
            (c for c in self._ledger_watch if session_ledger.ledger_key(c) == conductor_key),
            None,
        )
        if chat is None:
            return
        seen = SimpleNamespace(
            item_id=str(getattr(item, "item_id", "") or ""),
            title=str(getattr(item, "title", "") or ""),
            state=str(getattr(item, "state", "") or ""),
            status=str(getattr(item, "status", "") or ""),
            last_report_at=str(getattr(item, "last_report_at", "") or ""),
            summary=str(getattr(item, "summary", "") or ""),
            worker_session_key=str(getattr(item, "worker_session_key", "") or worker),
            artifacts=dict(getattr(item, "artifacts", None) or {}),
            failed_outcome="",
        )
        task = asyncio.get_running_loop().create_task(self._report_seen(chat, seen))
        self._report_tasks.add(task)
        task.add_done_callback(self._report_tasks.discard)

    async def _report_seen(self, chat: str, it: Any) -> None:
        mark = (chat, it.item_id)
        if mark not in self._ledger_seen:
            # A report is always news: an item not polled yet is compared to nothing.
            self._ledger_seen[mark] = (it.state, "", "")
        if it.status == "done":
            # The worker's done report as a file in the notes folder, so its item can
            # carry a machine-checkable bar (internal e2e v9, GPT M5); a report whose
            # requested effect did not happen is kept apart (e2e v10, GPT M6).
            it.failed_outcome = self.worker_failure(it)
            try:
                from kiro_crew.dashboard.handlers import swarm as swarm_routes

                notes = await asyncio.to_thread(swarm_routes._plan_notes, self.state, chat)
                if notes is not None:
                    await asyncio.to_thread(
                        swarm_routes.write_worker_output, notes, it.title, it, it.failed_outcome
                    )
            except Exception:
                logger.warning("swarm: report of %s not written", it.item_id, exc_info=True)
        try:
            await self._ledger_item_seen(chat, it)
        except Exception:
            logger.warning("swarm: report on %s not handled", it.item_id, exc_info=True)

    def worker_failure(self, it: Any) -> str:
        """Why a worker's done report did not do what its item asked, ``""`` when it did:
        its own ``artifacts.outcome`` says refused or failed, or (a poster) its last
        ``swarm_publish`` was refused or never made (e2e v10, GPT M6)."""
        artifacts = getattr(it, "artifacts", None) or {}
        outcome = str(artifacts.get("outcome") or "").strip().lower()
        if outcome in FAILED_OUTCOMES:
            return f"the worker reported outcome {outcome}"
        worker = str(getattr(it, "worker_session_key", "") or "")
        slot = self.state.get_slot(worker) if worker else None
        if getattr(slot, "agent", "") != swarm_mode.SWARM_POSTER_AGENT:
            return ""
        last = PUBLISH_OUTCOMES.get(worker) or PUBLISH_OUTCOMES.get(
            str(getattr(slot, "key", "") or "")
        )
        if last is None:
            return "the poster reported done without a recorded swarm_publish"
        return last[1] if last[0] != "ok" else ""

    def note_orchestrator_steer(self, worker: str) -> None:
        """The orchestrator's own message to its worker *worker* went out (the own-worker
        send rung): a fallback Kiro Crew would send after it is not sent twice, and one
        sent just after Kiro Crew's fallback is recorded as a duplicate on the step
        (internal 9a118d6, F2)."""
        now = self.clock()
        self._steered[worker] = now
        sent = self._fallback_sent.get(worker)
        if sent is None or now - sent[0] > FALLBACK_DUPLICATE_SECS:
            return
        try:
            task = asyncio.get_running_loop().create_task(
                self._note_duplicate(sent[1], sent[2], now)
            )
        except RuntimeError:
            return
        self._report_tasks.add(task)
        task.add_done_callback(self._report_tasks.discard)

    async def _note_duplicate(self, chat: str, step_id: str, at: float) -> None:
        from kiro_crew import swarm_plan as sp
        from kiro_crew.dashboard.handlers import swarm as swarm_routes

        notes = await asyncio.to_thread(swarm_routes._plan_notes, self.state, chat)
        if notes is None:
            return
        async with self.lock(plan_lock_key(chat)):
            plan = await asyncio.to_thread(sp.read, notes)
            step = sp.by_id(plan, step_id)
            if step is None or not isinstance(step.get("fallback_applied"), dict):
                return
            step["fallback_applied"]["duplicate_steer_at"] = at
            step["fallback_applied"]["duplicate_by"] = "the orchestrator"
            await asyncio.to_thread(sp.write, notes, plan)

    async def _plan_item(
        self,
        chat: str,
        it: Any,
        before: tuple[str, str, str] | None,
        sig: tuple[str, str, str],
    ) -> bool:
        """Move the plan step bound to worker item *it* (e2e v7, GPT M2); ``True`` when
        the orchestrator was woken about it. An item on no step: ``False``."""
        from kiro_crew import swarm_plan as sp
        from kiro_crew.dashboard.handlers import swarm as swarm_routes

        notes = await asyncio.to_thread(swarm_routes._plan_notes, self.state, chat)
        if notes is None:
            return False
        item_id = str(getattr(it, "item_id", "") or "")
        title = str(getattr(it, "title", "") or "")
        summary = " ".join(str(getattr(it, "summary", "") or "").split())[:300]
        steer = ""
        why = ""
        async with self.lock(plan_lock_key(chat)):
            plan = await asyncio.to_thread(sp.read, notes)
            if not plan:
                return False
            step = next((x for x in plan["steps"] if x.get("item") == item_id), None)
            changed = False
            if step is None:
                cand = sp.step_of_title(plan, title)
                if cand is None or cand.get("item") or cand.get("state") != sp.WAITING:
                    return False
                cand["item"] = item_id
                cand["state"] = sp.RUNNING
                step, changed = cand, True
            name = f"step {step['id']} ({step['title']})"
            if before is not None and before != sig:
                state, status, _ = sig
                moved = state != before[0]
                report = sig[1:] != before[1:]
                settled = step.get("state") in sp.SETTLED
                # A step settles on its item's acceptance check, never on the worker's
                # own "done": the goal closed before accept_eval ran, and the item it
                # then abandoned flipped the step to skipped (internal 9a118d6, F1).
                if moved and state == "accepted":
                    if not settled:
                        sp.settle(step, note=f"worker item {item_id} accepted")
                        why = f"{name} settled {step['state']}: worker item {item_id} accepted"
                elif moved and state == "rejected" and step.get("outcome_failed"):
                    # Its requested effect did not happen: the step stays blocked, so the
                    # goal does not close on it (e2e v10, GPT M6).
                    if not settled:
                        sp.hold(step, f"its item was rejected: {step['outcome_failed']}")
                        why = (
                            f"{name} stays blocked: {step['outcome_failed']}; tell the "
                            "person, or skip the step with swarm_status step="
                        )
                elif moved and state == "rejected":
                    if not settled:
                        step["state"] = sp.FAILED
                        step["held_by"] = ""
                        step["note"] = f"worker item {item_id} failed its acceptance check"
                        why = f"{name} failed: worker item {item_id} was rejected"
                elif moved and state == "abandoned":
                    if not settled:
                        step["state"] = sp.SKIPPED
                        why = f"{name} is skipped: worker item {item_id} was abandoned"
                elif (
                    report
                    and status == "done"
                    and bool(str(getattr(it, "failed_outcome", None) or ""))
                ):
                    failed = str(it.failed_outcome)
                    step["outcome_failed"] = failed
                    if not settled:
                        sp.hold(step, f"its worker reported done, but {failed}")
                        why = (
                            f"{name} is blocked: its worker reported done, but {failed}. "
                            "The step is not done and its file bar does not pass (the "
                            "report is kept as a .failed.md file). Only the person edits "
                            "notes/destinations.md: tell them what it needs, or close the "
                            "step as skipped with swarm_status step="
                        )
                elif report and status == "done":
                    if not settled:
                        step["state"] = sp.RUNNING
                        step["held_by"] = ""
                        step["note"] = "its worker reported done; its acceptance check decides"
                        why = (
                            f"{name}: its worker reported done (item {item_id}); check its "
                            "acceptance now (accept_eval): the step settles on the result"
                        )
                elif report and status == "question":
                    if step.get("fallback"):
                        worker = str(getattr(it, "worker_session_key", "") or "")
                        asked = self.clock()
                        step["partial"] = True
                        step["state"] = sp.RUNNING
                        step["held_by"] = ""
                        step["note"] = f"fallback applied to the worker's question: {summary}"[:300]
                        answered = self._steered.get(worker, -1.0) >= asked - SETTLE_EVERY_SECS
                        step["fallback_applied"] = {
                            "at": asked,
                            "question": summary[:200],
                            "by": "the orchestrator" if answered else "Kiro Crew",
                        }
                        steer = "" if answered else worker
                        why = (
                            f"{name}: its worker asked a question ({summary}). The goal's "
                            "fallback answers it"
                            + (
                                ", which you already sent"
                                if answered
                                else f", so Kiro Crew sent the worker the fallback "
                                f"({step['fallback']}); do not answer it again"
                            )
                            + ". The step settles partial. Do not ask the person"
                        )
                    else:
                        sp.hold(step, f"its worker's question: {summary}")
                        why = (
                            f"{name} is held on its worker's question: {summary}. Answer it "
                            "yourself with steer when the goal or the worker's brief already "
                            "decides it; ask the person only for credentials or a sign-in, "
                            "money past the budget, something that cannot be undone, or a "
                            f"choice the goal leaves to the person. Steps that do not wait on "
                            f"{step['id']} go on"
                        )
                elif report and status == "blocked":
                    sp.hold(step, f"its worker is blocked: {summary}")
                    why = f"{name} is held: its worker is blocked ({summary}); steps that do not wait on it go on"
                elif report and step.get("state") == sp.HELD:
                    step["state"] = sp.RUNNING
                    step["held_by"] = ""
                changed = changed or bool(why) or report
            if changed:
                await asyncio.to_thread(sp.write, notes, plan)
        if steer:
            self._fallback_sent[steer] = (self.clock(), chat, str(step["id"]))
            await self._deliver(
                chat,
                steer,
                "[Kiro Crew] Your question is answered by the goal's fallback, without the "
                f"person: {step['fallback']} Apply it now, finish with what you have, and "
                "report done, saying what is partial.",
            )
        if why:
            await self.plan_changed(chat, why)
            return True
        return False

    async def plan_changed(self, chat: str, why: str = "") -> None:
        """After a plan step moved: wake the orchestrator with *why* and the next ready
        steps; once every step has settled, close the goal (e2e v7, GPT M2)."""
        from kiro_crew import swarm_plan as sp
        from kiro_crew.dashboard.handlers import swarm as swarm_routes

        notes = await asyncio.to_thread(swarm_routes._plan_notes, self.state, chat)
        if notes is None:
            return
        # A goal already closed (the orchestrator's own close abandoning its items)
        # is not closed again, and its step changes wake nobody: that close has its
        # own one wake (internal bb36365, F1).
        already = await swarm_routes._goal_closed(self.state, chat)
        async with self.lock(plan_lock_key(chat)):
            plan = await asyncio.to_thread(sp.read, notes)
            if not plan:
                return
            if already:
                if sp.all_settled(plan) and not plan.get("closed"):
                    plan["closed"] = True
                    await asyncio.to_thread(sp.write, notes, plan)
                return
            closing = sp.all_settled(plan) and not plan.get("closed")
            if closing:
                plan["closed"] = True
                await asyncio.to_thread(sp.write, notes, plan)
        if closing:
            states = ", ".join(f"{x['id']} {x['state']}" for x in plan["steps"])
            closed = await swarm_routes.close_goal(
                self.state, self, chat, f"every plan step settled ({states})"
            )
            # Say a total was written only when it was (internal ffac02c, F1).
            line = str((closed or {}).get("total_line") or "")
            total = (
                f"wrote the goal's total so far to decisions.md ({line.split(' credits')[0]} "
                "credits), and rewrites it once your last turn settles"
                if line
                else "writes the goal's final total to decisions.md once the last turns " "settle"
            )
            await self.wake_orchestrator(
                chat,
                (why + "; " if why else "")
                + f"every plan step settled ({states}), so Kiro Crew closed the goal and "
                + total
                + ": report the outcome to the person; do not write a total of your own",
                urgent=True,
            )
        elif why:
            await self.wake_orchestrator(chat, why + "; " + sp.ready_text(plan), urgent=True)

    async def _plan_run_settled(self, root: str, kind: str) -> str:
        """Settle the plan step run *root* was started for; the wake line, ``""``."""
        from kiro_crew import swarm_plan as sp
        from kiro_crew.dashboard.handlers import swarm as swarm_routes

        chat = sb.chat_of(root)
        notes = await asyncio.to_thread(swarm_routes._plan_notes, self.state, chat)
        if notes is None:
            return ""
        async with self.lock(plan_lock_key(chat)):
            plan = await asyncio.to_thread(sp.read, notes)
            step = next(
                (x for x in plan.get("steps") or [] if x.get("run") == sb.run_of(root)), None
            )
            if step is None or step.get("state") in sp.SETTLED:
                return ""
            sp.settle(step, partial=kind != sb.STATE_ACCEPTED, note=f"run {sb.run_of(root)} {kind}")
            await asyncio.to_thread(sp.write, notes, plan)
        return f"step {step['id']} ({step['title']}) settled {step['state']}; " + (
            "" if sp.all_settled(plan) else sp.ready_text(plan)
        )

    async def _flush_facilitator(self, chat: str) -> None:
        pending = self._fac_pending.pop(chat, [])
        if not pending:
            return
        self._fac_wake_at[chat] = self.clock()
        head = pending[:5]
        more = len(pending) - len(head)
        text = "; ".join(head) + (f"; and {more} more" if more else "")
        await self._deliver(chat, chat, facilitator_wake_text(text))

    async def _deliver(self, root: str, key: str, text: str, *, seed: bool = False) -> bool:
        """Queue or run *text* on *key* as the ``swarm`` gateway prompt kind."""
        from kiro_crew.dashboard.chat_utils_injected_rows import SWARM_PROMPT_KIND

        slot = self.state.get_slot(key)
        if slot is None:
            return False
        try:
            from kiro_crew.dashboard.chat import _run_chat
            from kiro_crew.dashboard.session_deliver import drain_behind_waiting

            ids_before = {item["id"] for item in getattr(slot, "_queue", [])}
            ran = slot.enqueue_or_run_prompt(
                text,
                functools.partial(_run_chat, _synthetic_payload=True, _text_injected=True),
                self.state,
                gateway_prompt_kind=SWARM_PROMPT_KIND,
                behind_waiting=True,
            )
            if not ran and not getattr(slot, "running", False):
                ran = await drain_behind_waiting(self.state, slot, ids_before)
            self.state.push_slots_update()
            if ran:
                await self._turn_started(root, key)
            # Started, or queued for the slot's drain: either way it was delivered.
            # Only a missing slot or a failure to hand it over is ``False``.
            return True
        except Exception:
            logger.warning("swarm: delivery to %s failed", key, exc_info=True)
            return False

    # ── budget (5.4) ───────────────────────────────────────────────────────

    def approval_wait(self, key: str) -> dict[str, Any] | None:
        """``{"since", "approval_id"}`` while session *key* waits on an approval card.

        Read off the slot's own pending approval futures; *since* is when this
        runtime first saw the oldest of them (it keeps the time while the set only
        grows). ``None`` when nothing is pending.
        """
        slot = self.state.get_slot(key)
        futures = getattr(slot, "_approval_futures", None) if slot is not None else None
        pending = (
            frozenset(a for a, f in dict(futures).items() if not f.done())
            if isinstance(futures, dict)
            else frozenset()
        )
        if not pending:
            self._approval_waits.pop(key, None)
            return None
        held = self._approval_waits.get(key)
        since = held[1] if held is not None and held[0] & pending else self.clock()
        self._approval_waits[key] = (pending, since)
        first = sorted(pending)[0]
        records = getattr(self.state, "_pending_approvals", None)
        record = records.get(first) if isinstance(records, dict) else None
        tool = str((record or {}).get("tool") or "") if isinstance(record, dict) else ""
        raw = (record or {}).get("tool_input") if isinstance(record, dict) else ""
        # The card's (already redacted) input, one line and trimmed, so a wake can say
        # which command waits (e2e v7, Opus N26).
        text = raw if isinstance(raw, str) else json.dumps(raw, default=str) if raw else ""
        one = " ".join(str(text).split())
        trimmed = one[:CARD_INPUT_CHARS] + ("..." if len(one) > CARD_INPUT_CHARS else "")
        return {"since": since, "approval_id": first, "tool": tool, "input": trimmed}

    def _live_stats(self, key: str) -> tuple[float, int | None] | None:
        """``(credits, id of the billing-stats object)`` of *key*'s running turn, else
        ``None`` when no turn is running."""
        slot = self.state.get_slot(key)
        if slot is None or not getattr(slot, "running", False):
            return None
        from kiro_crew.providers.base import resolve_billing_stats

        provider = provider_for(self.state, slot)
        stats = resolve_billing_stats(getattr(provider, "_client", provider))
        if stats is None:
            stats = resolve_billing_stats(provider)
        credits = getattr(stats, "credits", None)
        value = float(credits) if isinstance(credits, (int, float)) else 0.0
        return value, (id(stats) if stats is not None else None)

    def _ended_stats_id(self, key: str) -> int | None:
        slot = self.state.get_slot(key)
        if slot is None:
            return None
        from kiro_crew.providers.base import resolve_billing_stats

        provider = provider_for(self.state, slot)
        stats = resolve_billing_stats(getattr(provider, "_client", provider))
        return id(stats) if stats is not None else None

    def _live_credits(self, key: str) -> float | None:
        live = self._live_stats(key)
        return None if live is None else live[0]

    async def _sample(self, root: str, events: list[dict[str, Any]], now: float) -> None:
        ledger = self.budgets.get(root)
        budget = sb.budget_of(events)
        if ledger is None:
            return
        # Members only: the orchestrator's turns are booked to the chat, never to a
        # run (e2e v3, one booking rule).
        for key in sb.member_sessions(events):
            live = self._live_stats(key)
            if live is None:
                self._spared.discard(key)
                if key in ledger.in_flight:
                    ledger.end_turn(key, now, stats_id=self._ended_stats_id(key), member=True)
                    ledger.last_settle = 0.0  # reconcile at the next pass
                continue
            ledger.observe(
                key,
                live[0],
                now,
                stats_id=live[1],
                estimate=True,
                waiting=self.approval_wait(key) is not None,
            )
        if budget is None:
            return
        running = [k for k in ledger.in_flight if k != sb.chat_of(root)]
        total = ledger.settled + sum(ledger.in_flight.values())
        if not running:
            # Nothing runs: what is over is what settled, not a passing estimate.
            ledger.over = max(0.0, ledger.settled - budget)
        elif total > budget:
            over = total - budget
            if over > ledger.over:
                ledger.over = over
                await self.call(
                    root,
                    sb.system,
                    "spend",
                    settled=ledger.settled,
                    in_flight=sum(ledger.in_flight.values()),
                    reserve=ledger.reserve(),
                    margin=ledger.margin,
                    rate=ledger.rate,
                    over=over,
                )
        if sb.run_state(events) == sb.STATE_BUDGET:
            await self._drain(root, running)
            if not await self._maybe_release(root, events, now):
                await self._hold_tick(root, events, now)
            return
        await self._drain_check(root, events, ledger, budget, len(running))

    async def _drain_check(
        self, root: str, events: list[dict[str, Any]], ledger: _Budget, budget: float, running: int
    ) -> None:
        """Reach the budget when the running turns' reserve no longer fits (5.4)."""
        start = sb.start_event(events) or {}
        allowance = float(start.get("allowance") or 0.0)
        if sb.must_drain(
            budget=budget,
            settled=ledger.settled,
            in_flight=ledger.in_flight.values(),
            reserve=ledger.reserve(),
            running=running,
            allowance_unspent=max(0.0, allowance - ledger.facilitator_spent_after),
        ):
            await self.budget_reached(root)

    async def _turn_started(self, root: str, key: str) -> None:
        """A turn Kiro Crew just started on member *key*: count it now, not at the next sample.

        Turns can start and end between two samples, so without this a run could
        miss its budget stop for turns it started itself.
        """
        ledger = self.budgets.get(root)
        if ledger is None or key == sb.chat_of(root):
            return
        live = self._live_stats(key)
        if live is None:
            return
        ledger.observe(key, live[0], self.clock(), stats_id=live[1], estimate=True)
        events = await self.events(root)
        budget = sb.budget_of(events)
        if budget is None or sb.run_state(events) != sb.STATE_RUNNING:
            return
        running = sum(1 for k in ledger.in_flight if k != sb.chat_of(root))
        await self._drain_check(root, events, ledger, budget, running)

    async def _settle(
        self,
        root: str,
        events: list[dict[str, Any]],
        *,
        force: bool = False,
        until: float | None = None,
    ) -> None:
        """Re-read the run's credits from the usage log into the ledger.

        *until* bounds the rows read (the final settle of an ended run), so a
        facilitator turn after the end is not the run's spend.
        """
        ledger = self.budgets.get(root)
        if ledger is None:
            return
        now = self.clock()
        if not force and now - ledger.last_settle < SETTLE_EVERY_SECS:
            return
        ledger.last_settle = now
        start = sb.start_event(events) or {}
        started_at = float(start.get("at") or now)
        # Members only: the orchestrator is booked to the chat (``chat_spend``).
        keys = [r["session"] for r in sb.slots_of(events).values() if r["session"]]
        landed: dict[str, float] = {}
        stamps: dict[str, list[float]] = {}

        run_model = ledger.model
        # The model each member session ran on: a mixed roster teaches each model its
        # own rate (handoff (b), GPT M3).
        try:
            brief_obj: sb.Brief | None = sb.parse_brief(sb.brief_of(events) or {})
        except sb.SwarmError:
            brief_obj = None
        key_models: dict[str, str] = {}
        for r in sb.slots_of(events).values():
            if r["session"]:
                named = str(r.get("model") or "")
                if not named and brief_obj is not None:
                    named = brief_obj.model_for(str(r["slot"]), str(r["role"]))
                key_models[str(r["session"])] = named or run_model

        def _sum() -> dict[str, float]:
            from kiro_crew.dashboard.handlers.usage_spend import slot_turn_usage

            days = max(1.0, (now - started_at) / 86400 + 1)
            out: dict[str, float] = {}
            stamps.clear()
            for key in keys:
                total = 0.0
                for row in slot_turn_usage(key, days):
                    ts = row.get("ts") or ""
                    try:
                        from datetime import datetime

                        t = datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()
                    except ValueError:
                        t = now
                    if until is not None and t > until:
                        continue
                    if t >= started_at and isinstance(row.get("credits"), (int, float)):
                        total += float(row["credits"])
                        landed[key] = max(landed.get(key, 0.0), t)
                        stamps.setdefault(key, []).append(t)
                        d = row.get("duration_ms")
                        if key != sb.chat_of(root) and isinstance(d, (int, float)):
                            # A member turn teaches the rate of the model it ran on
                            # (its usage row's, else its slot's, else the run's); the
                            # orchestrator's never does.
                            record_member_turn(
                                str(row.get("model") or key_models.get(key) or run_model),
                                key,
                                str(ts),
                                t,
                                float(row["credits"]),
                                float(d) / 1000.0,
                            )
                out[key] = total
            return out

        try:
            by = await asyncio.to_thread(_sum)
        except Exception:
            logger.debug("swarm settle failed for %s", root, exc_info=True)
            return
        changed = by != ledger.settled_by
        ledger.settled_by = by
        ledger.stamps = stamps
        ledger.settled = sum(by.values())
        for key in list(ledger.in_flight):
            # A turn whose bill just landed leaves in-flight in this same pass, so it
            # is never counted twice (e2e v3, Opus N8).
            began = ledger.turn_start.get(key)
            if began is not None and landed.get(key, 0.0) >= began:
                ledger.end_turn(key, now, stats_id=self._ended_stats_id(key), member=True)
        if changed:
            swarm_mode.invalidate_daily(root)
            if until is None and round(ledger.settled, 4) != ledger.last_spend_event:
                # The settled figure, live (at most once per settle): the board and
                # run.json show spend while the run runs, not only at its end.
                ledger.last_spend_event = round(ledger.settled, 4)
                await self.call(
                    root,
                    sb.system,
                    "spend",
                    settled=round(ledger.settled, 4),
                    in_flight=round(sum(ledger.in_flight.values()), 4),
                    reserve=round(ledger.reserve(), 4),
                    by={k: round(v, 4) for k, v in by.items()},
                    when=lambda ev: sb.run_state(ev) in sb.LIVE_STATES,
                )
                await self._write_manifest(root)
        budget = sb.budget_of(events)
        if budget is not None:
            allowance = float(start.get("allowance") or 0.0)
            limit = budget - allowance
            fac = by.get(sb.chat_of(root), 0.0)
            members = ledger.settled - fac
            ledger.facilitator_spent_after = (
                max(0.0, ledger.settled - limit) if members + fac > limit else 0.0
            )

    async def budget_reached(self, root: str) -> None:
        async with self.lock(root):
            written = await self.call(
                root,
                sb.system,
                "budget_reached",
                when=lambda ev: sb.run_state(ev) in (sb.STATE_RUNNING, sb.STATE_VERIFYING),
            )
        if written is None:
            return
        audit(root, "budget_reached", "ok")
        events = await self.events(root)
        await asyncio.to_thread(
            swarm_hold.add_reason, root, swarm_hold.REASON_BUDGET, sb.member_sessions(events)
        )
        running = [
            k
            for k in sb.member_sessions(events)
            if (s := self.state.get_slot(k)) and getattr(s, "running", False)
        ]
        # Owed before the stop, as Pause owes them, so a raise hands each stopped
        # turn back once (5.4, "Release keeps the debt until it is paid").
        for key in running:
            await asyncio.to_thread(swarm_hold.owe_turn, root, key)
        await self._drain(root, running)
        await self._wake_all(
            root, "the run was held at its budget; read the board for its state", exempt=True
        )
        # One orchestrator wake per hold (e2e v6, Opus N22), sent once the stopped
        # turns have settled, with the settled spend and the panel's own figure: a
        # wake sent at the stop carried a pre-settle figure (e2e v7, Opus N24).
        self._hold_clear(root)
        self._hold_wake[root] = self.clock()

    def _hold_clear(self, root: str) -> None:
        self._hold_wake.pop(root, None)
        self._hold_real.pop(root, None)
        self._hold_idle_woken.discard(root)

    def release_figure(self, root: str, events: list[dict[str, Any]]) -> float | None:
        """The budget a raise should reach so each member with work left gets one more
        turn at the run model's measured per-turn cost (e2e v8, Opus N27); never below
        :meth:`budget_needed`, the stop rule's own figure."""
        needed = self.budget_needed(root, events)
        ledger = self.budgets.get(root)
        if needed is None or ledger is None:
            return needed
        cost = model_turn_cost(ledger.model)
        if cost is None or cost <= ledger.reserve():
            return needed
        start = sb.start_event(events) or {}
        allowance = max(0.0, float(start.get("allowance") or 0.0) - ledger.facilitator_spent_after)
        woken = max(1, len(self.work_left(events, self.clock())))
        measured = ledger.settled + sum(ledger.in_flight.values()) + allowance + cost * woken
        return round(max(needed, measured), 4)

    def _hold_figures(self, root: str, events: list[dict[str, Any]], ledger: _Budget) -> str:
        """The settled spend and the panel's own release figure, for a hold wake."""
        from kiro_crew.dashboard.handlers import swarm as swarm_routes

        budget = sb.budget_of(events) or 0.0
        needed = self.release_figure(root, events)
        raise_to = swarm_routes._shown_needed(needed, budget, ledger.reserve())
        head = f"settled {ledger.settled:g} of {budget:g} credits"
        passing = [
            pid
            for pid, r in sb.evaluate_proposals(events, self.clock()).items()
            if r["status"] == "accepted" and not r["verdict"]
        ]
        if passing:
            # Never let a hold read as "nothing accepted" (e2e v10, Opus N36).
            head = (
                f"proposal {', '.join(passing)} meets the completion rule, so the run "
                "ends accepted at once; " + head
            )
        if raise_to is None:
            return head + "; no raise is needed, the hold lifts by itself"
        finish = swarm_routes._finish_turn(self, root, events, ledger)
        return (
            head
            + f"; a raise to {raise_to:g} releases the hold (the panel's figure)"
            + (f", and {finish:g} lets each live member finish one turn" if finish else "")
        )

    async def _hold_tick(self, root: str, events: list[dict[str, Any]], now: float) -> None:
        """A held run that did not release: its settled wake, a pre-approved raise, and
        one idle wake before the time limit (e2e v7, Opus N24/N25)."""
        ledger = self.budgets.get(root)
        budget = sb.budget_of(events)
        if ledger is None or budget is None:
            return
        quiet = self._hold_quiet.get(root)
        settled = (
            quiet is not None
            and now - quiet >= HOLD_RELEASE_SETTLE_SECS
            and ledger.last_settle > quiet
        )
        since = self._hold_wake.get(root)
        if since is not None and not settled and now - since >= HOLD_WAKE_WAIT_SECS:
            self._hold_wake.pop(root, None)
            await self.wake_facilitator(
                root,
                f"the run was held at its budget: settled {ledger.settled:g} of {budget:g} "
                "credits so far; the stopped turns are still settling, and the hold may "
                "lift by itself once they settle. Tell the person.",
            )
            return
        if not settled:
            return
        if root not in self._hold_real:
            self._hold_wake.pop(root, None)
            self._hold_real[root] = now
            if await self._apply_pre_approved(root, events, ledger, budget):
                return
            await self.wake_facilitator(
                root,
                "the run is held at its budget and the stopped turns have settled: "
                + self._hold_figures(root, events, ledger)
                + ". Tell the person.",
            )
            return
        held_for = now - self._hold_real[root]
        if held_for >= HOLD_IDLE_WAKE_SECS + HOLD_END_SECS:
            # No raise came: end the run now with its proposals' state, not at the
            # time limit (e2e v8, Opus N25).
            why = (
                f"held at its budget with no raise for {int(held_for // 60)} min "
                f"(settled {ledger.settled:g} of {budget:g}); " + proposal_state_text(events, now)
            )
            await self.wake_facilitator(root, f"the run ends now as expired: {why}", urgent=True)
            await self.finish(root, sb.STATE_EXPIRED, why)
            return
        if root in self._hold_idle_woken or held_for < HOLD_IDLE_WAKE_SECS:
            return
        self._hold_idle_woken.add(root)
        if root in self._hold_reminded:
            return  # one reminder per run (Opus N29)
        self._hold_reminded.add(root)
        await self.wake_facilitator(
            root,
            "the run is still held at its budget with nothing running: "
            + self._hold_figures(root, events, ledger)
            + f"; with no raise it ends as expired in {int(HOLD_END_SECS // 60)} min. "
            'If the goal limits how often the person is told ("tell me once"), that '
            "limit wins: call nothing_to_do and write no text, so the person gets no "
            "message; otherwise tell the person once more.",
        )

    async def _apply_pre_approved(
        self, root: str, events: list[dict[str, Any]], ledger: _Budget, budget: float
    ) -> bool:
        """Apply the brief's pre-approved raise once on a real hold; ``True`` when it
        released the hold (logged as the person's pre-approval, e2e v7 Opus N25)."""
        brief = sb.brief_of(events) or {}
        extra = float(brief.get("pre_approved_raise") or 0.0)
        if extra <= 0 or any(
            e.get("kind") == "budget_raised" and e.get("pre_approved") for e in events
        ):
            return False
        to = round(budget + extra, 2)
        # Sized against what a turn really costs for the members it wakes (Opus N27).
        cost = model_turn_cost(ledger.model) or ledger.reserve()
        woken = len(self.work_left(events, self.clock()))
        room = to - ledger.settled - sum(ledger.in_flight.values())
        buys = (
            f"; it buys about {max(0, int(room // cost))} member turns at the measured "
            f"{cost:.3g} a turn, for the {woken} member(s) with work left"
        )
        out = await self.raise_budget(root, to, who=PRE_APPROVED_WHO, pre_approved=True)
        try:
            from kiro_crew.dashboard.handlers import swarm as swarm_routes

            await swarm_routes._note_decision(
                self.state,
                root,
                f"run {sb.run_of(root)} budget "
                + (
                    f"raised from {budget:g} to {to:g} by the person's pre-approval in the "
                    f"brief (up to {extra:g} credits, once): settled {ledger.settled:g}" + buys
                    if out.get("ok")
                    else f"not raised: the person's pre-approved {extra:g} credits do not "
                    f"cover it ({out.get('reason', '')})"
                ),
            )
        except Exception:
            logger.debug("swarm: pre-approved raise not noted for %s", root, exc_info=True)
        if not out.get("ok"):
            return False
        audit(root, "pre_approved_raise", "ok", f"{budget:g} -> {to:g}")
        await self.wake_facilitator(
            root,
            f"the run was held at its budget for real (settled {ledger.settled:g} of "
            f"{budget:g}); Kiro Crew applied the person's pre-approved raise to {to:g} "
            "(logged in decisions.md and the raise log), and the members go on. Tell the person.",
        )
        return True

    async def _maybe_release(self, root: str, events: list[dict[str, Any]], now: float) -> bool:
        """Release a budget hold by itself once the turns it stopped have settled and
        the settled spend leaves at least one member step (the reserve) below the
        budget: a hold that fired on a high live estimate (e2e v6, Opus N22: 0.09/s
        estimated, 0.062/s real, settled 13.31 of 22) does not sit until a raise.
        ``True`` when released."""
        ledger = self.budgets.get(root)
        budget = sb.budget_of(events)
        if ledger is None or budget is None or sb.run_state(events) != sb.STATE_BUDGET:
            self._hold_quiet.pop(root, None)
            return False
        members = sb.member_sessions(events)
        busy = any(k in ledger.in_flight for k in members) or any(
            getattr(self.state.get_slot(k), "running", False) for k in members
        )
        if busy:
            self._hold_quiet.pop(root, None)
            return False
        quiet = self._hold_quiet.setdefault(root, now)
        # The stopped turns' bills land when they end: wait one settle after quiet.
        if now - quiet < HOLD_RELEASE_SETTLE_SECS or ledger.last_settle <= quiet:
            return False
        needed = self.budget_needed(root, events)
        if needed is None or budget - needed < ledger.reserve():
            return False
        released = await self.call(
            root,
            sb.system,
            "hold_released",
            settled=round(ledger.settled, 4),
            budget=budget,
            when=lambda ev: sb.run_state(ev) == sb.STATE_BUDGET,
        )
        if released is None:
            return False
        self._hold_quiet.pop(root, None)
        ledger.over = 0.0
        await self._lift(root, swarm_hold.REASON_BUDGET)
        audit(root, "hold_released", "ok", f"settled {ledger.settled:g} of {budget:g}")
        try:
            from kiro_crew.dashboard.handlers import swarm as swarm_routes

            await swarm_routes._note_decision(
                self.state,
                root,
                f"run {sb.run_of(root)} hold released: settled {ledger.settled:g} of "
                f"{budget:g} (the stopped turns settled with room left)",
            )
        except Exception:
            logger.debug("swarm: hold release not noted for %s", root, exc_info=True)
        # Only members with work left (e2e v8, Opus N27): a member whose last turn
        # ended with nothing to do is not paid to read the board again.
        for key in sorted(self.work_left(events, now)):
            self._queue_wake(
                key,
                f"{_RELEASE_TEXT}: settled {ledger.settled:g} of {budget:g}; keep working",
                True,
            )
        await self._flush_wakes(root)
        unsent = root in self._hold_wake
        self._hold_clear(root)
        await self.wake_facilitator(
            root,
            (
                "the run was held at its budget on the estimate and released by itself "
                if unsent
                else "the budget hold is released by itself "
            )
            + f"once the stopped turns settled: settled {ledger.settled:g} of {budget:g}; "
            "the members go on, and no raise is needed",
        )
        return True

    async def _drain(self, root: str, keys: list[str]) -> None:
        """Stop every running member and checker turn; escalate after the grace."""
        from kiro_crew.dashboard.chat_handlers import stop_slot_turn

        now = self.clock()
        ledger = self.budgets.get(root)
        budget = sb.budget_of(await self.events(root)) if ledger is not None else None
        for key in keys:
            if key == sb.chat_of(root):
                continue
            slot = self.state.get_slot(key)
            if slot is None or not getattr(slot, "running", False):
                self._draining.pop(key, None)
                continue
            if self._seed_turn_spared(ledger, budget, key):
                # A member's seed turn is never cancelled on an estimate alone (B4): it
                # finishes and settles, and the hold applies to its next turn. Only a
                # settled spend at the budget stops it.
                self._spared.add(key)
                continue
            if key in self._spared or self.approval_wait(key) is not None:
                # A turn waiting on a person's card keeps its card and finishes; the
                # hold applies to its next turn (e2e v3, Opus N7).
                self._spared.add(key)
                continue
            first = self._draining.get(key)
            try:
                if first is None:
                    self._draining[key] = now
                    await stop_slot_turn(self.state, slot, source="swarm:drain", escalate=False)
                elif now - first >= CANCEL_GRACE_SECS:
                    await stop_slot_turn(self.state, slot, source="swarm:drain", force=True)
                    self._draining.pop(key, None)
            except Exception:
                logger.warning("swarm drain of %s failed", key, exc_info=True)

    @staticmethod
    def _seed_turn_spared(ledger: _Budget | None, budget: float | None, key: str) -> bool:
        """Whether *key*'s running turn is its seed turn (the first this run's ledger
        saw) and only the estimate, not the settled spend, has reached *budget*."""
        if ledger is None or budget is None or ledger.settled >= budget:
            return False
        return len(ledger.turns.get(key) or ()) == 1

    async def raise_budget(
        self, root: str, to: float, *, who: str = sb.PERSON, pre_approved: bool = False
    ) -> dict[str, Any]:
        events = await self.events(root)
        current = sb.budget_of(events)
        if current is None:
            return {"ok": False, "code": "no_budget", "reason": "this run has no budget"}
        if sb.run_state(events) not in sb.LIVE_STATES:
            return {"ok": False, "code": "not_running", "reason": "the swarm is not running"}
        if to <= current:
            return {
                "ok": False,
                "code": "invalid_value",
                "reason": f"the new budget must exceed {current:g}",
            }
        needed = self.budget_needed(root, events)
        if needed is not None and to <= needed:
            # A raise the stop rule would refuse at once: say what it takes instead
            # of lifting the hold for one tick.
            return {
                "ok": False,
                "code": "too_small",
                "reason": (
                    f"a budget of {to:g} would hold the run again at once: settled + "
                    f"running + one reserve per member is {needed:g}. Raise it to at least {raise_floor(needed):g}."
                ),
                "needed": raise_floor(needed),
            }
        await self.call(
            root,
            sb.system,
            "budget_raised",
            to=float(to),
            who=who,
            **({"pre_approved": True} if pre_approved else {}),
            when=lambda ev: sb.run_state(ev) in sb.LIVE_STATES,
        )
        self._hold_clear(root)
        # A release wake still pending is stale once the budget is raised: each member
        # hears of the raise and its new budget instead (e2e v9, Opus N33).
        rec = swarm_hold.record(root) or {}
        for member in list((rec.get("pending") or {}).keys()):
            reasons = await asyncio.to_thread(swarm_hold.take_pending, root, member)
            kept = [r for r in reasons if not r.startswith(_RELEASE_TEXT)]
            if len(kept) < len(reasons):
                kept.append(f"the budget was raised from {current:g} to {to:g}; keep working")
            for r in kept:
                await asyncio.to_thread(swarm_hold.add_pending, root, member, r)
        await self._lift(root, swarm_hold.REASON_BUDGET)
        if root in self.budgets:
            self.budgets[root].over = 0.0
        audit(root, "budget_raised", "ok", f"{current:g} -> {to:g}")
        return {"ok": True, "budget": to}

    def budget_needed(self, root: str, events: list[dict[str, Any]]) -> float | None:
        """The budget a raise must reach for the run to go on, or ``None`` (no ledger).

        :func:`sb.stop_line` (the stop rule's own figure) with every member and checker
        a raise lets run counted at the reserve: the turns running now, the turns the
        hold stopped and owes, and each bound member. A raise to it releases the hold,
        and the drain does not fire again on the same figures. Shown and enforced
        through :func:`raise_floor`, the cent above it.
        """
        ledger = self.budgets.get(root)
        if ledger is None:
            return None
        start = sb.start_event(events) or {}
        allowance = max(0.0, float(start.get("allowance") or 0.0) - ledger.facilitator_spent_after)
        running = sum(1 for k in ledger.in_flight if k != sb.chat_of(root))
        bound = len(sb.member_sessions(events))
        return round(
            sb.stop_line(
                settled=ledger.settled,
                in_flight=ledger.in_flight.values(),
                reserve=ledger.reserve(),
                running=max(running + 1, bound),
                allowance_unspent=allowance,
            ),
            4,
        )

    # ── hold (5.4) ─────────────────────────────────────────────────────────

    async def pause(self, root: str) -> None:
        events = await self.events(root)
        members = sb.member_sessions(events)
        await asyncio.to_thread(swarm_hold.add_reason, root, swarm_hold.REASON_PERSON, members)
        running = [
            k for k in members if (s := self.state.get_slot(k)) and getattr(s, "running", False)
        ]
        for key in running:
            await asyncio.to_thread(swarm_hold.owe_turn, root, key)
        await self._drain(root, running)
        cur = sb.open_check(events)
        if cur and isinstance(cur.get("deadline"), (int, float)):
            await self.call(
                root, sb.system, "check_suspend", left=max(0.0, cur["deadline"] - self.clock())
            )
        audit(root, "pause", "ok")

    async def resume(self, root: str) -> None:
        await self._lift(root, swarm_hold.REASON_PERSON)
        events = await self.events(root)
        cur = sb.open_check(events)
        if cur and cur.get("suspended_left") is not None:
            await self.call(
                root,
                sb.system,
                "check_resume",
                deadline=self.clock() + float(cur["suspended_left"]),
            )
        audit(root, "resume", "ok")

    async def _lift(self, root: str, reason: str) -> None:
        started = {}
        rec = swarm_hold.record(root) or {}
        for owed in rec.get("owed") or []:
            slot = self.state.get_slot(owed.get("member") or "")
            if slot is not None:
                started[owed["member"]] = int(getattr(slot, "_turns_started", 0) or 0)
        await asyncio.to_thread(swarm_hold.remove_reason, root, reason, started)
        only: set[str] | None = None
        if reason == swarm_hold.REASON_BUDGET:
            only = self.work_left(await self.events(root), self.clock())
        await self._retry_debts(root, only=only)

    def work_left(self, events: list[dict[str, Any]], now: float) -> set[str]:
        """The member sessions with work left after a budget hold (e2e v8, Opus N27): a
        voter who has not endorsed or challenged an open proposal, a non-author who can
        post a cite_read its evidence still lacks, and the author of one that is
        challenged or whose citation lacks a path or range it can fix. An author whose
        proposal only waits on other members' reads or endorsements has none (e2e v9,
        Opus N31). With no open proposal every member still works."""
        sessions = {
            sid: r["session"]
            for sid, r in sb.slots_of(events).items()
            if r["role"] == sb.ROLE_MEMBER and r["session"] and r["state"] in sb.BOUND_SLOT_STATES
        }
        live = [
            r
            for r in sb.evaluate_proposals(events, now).values()
            if r["status"] in ("open", "challenged", "evidence_missing")
        ]
        if not live:
            return set(sessions.values())
        work: set[str] = set()
        for row in live:
            for sid in sessions:
                if sid == row["by"]:
                    if row["open_challenges"] or author_can_fix(row):
                        work.add(sid)
                elif (
                    sid in row["live_voters"]
                    and sid not in row["counted_endorsers"]
                    and sid not in row["challenges"]
                ) or (sid in row["live_voters"] and others_must_read(row)):
                    work.add(sid)
        return {sessions[s] for s in work}

    def authors_without_work(self, events: list[dict[str, Any]], now: float) -> set[str]:
        """Slots whose only live proposal waits on other members alone (N31)."""
        out: set[str] = set()
        for row in sb.evaluate_proposals(events, now).values():
            if row["status"] not in ("open", "evidence_missing"):
                continue
            if not row["open_challenges"] and not author_can_fix(row):
                out.add(str(row["by"]))
        return out

    async def _retry_debts(self, root: str, *, only: set[str] | None = None) -> None:
        """Hand owed members back with Resume all's ``_hand_back``; then pending wakes.
        With *only*, a member outside it is settled without a turn (its debt paid, its
        pending wakes dropped): after a budget hold only members with work go on."""
        rec = swarm_hold.record(root)
        if not rec or rec.get("reasons"):
            return
        from kiro_crew.dashboard.handlers.crew_pause import _HANDED_BACK, _hand_back

        continued: set[str] = set()
        owed_rows = list(rec.get("owed") or [])
        if only is not None:
            # Members owing a read or an endorsement go first (Opus N31).
            events = await self.events(root)
            by = {str(r["by"]) for r in sb.evaluate_proposals(events, self.clock()).values()}
            authors = {str(row["session"]) for sid, row in sb.slots_of(events).items() if sid in by}
            owed_rows.sort(key=lambda o: str(o.get("member") or "") in authors)
        for owed in owed_rows:
            member = str(owed.get("member") or "")
            if only is not None and member not in only:
                await asyncio.to_thread(swarm_hold.paid, root, member)
                await asyncio.to_thread(swarm_hold.take_pending, root, member)
                continue
            try:
                outcome = await asyncio.shield(
                    _hand_back(self.state, member, stopped=True, started=owed.get("started"))
                )
            except Exception:
                outcome = "error"
            if outcome in _HANDED_BACK:
                await asyncio.to_thread(swarm_hold.paid, root, member)
                if outcome == "continued":
                    continued.add(member)
            elif outcome == "slot_empty":
                # The stopped turn was Kiro Crew's own prompt (a seed or a wake), which
                # Continue does not replay: settle the debt with one wake instead, so
                # the member starts a new turn from its transcript and the board.
                await asyncio.to_thread(swarm_hold.paid, root, member)
                await asyncio.to_thread(swarm_hold.take_pending, root, member)
                continued.add(member)
                await self._deliver(
                    root,
                    member,
                    wake_text(["your turn was stopped while the run was held; carry on"]),
                )
        rec = swarm_hold.record(root) or {}
        still_owed = {str(o.get("member") or "") for o in rec.get("owed") or []}
        for member in list((rec.get("pending") or {}).keys()):
            if member in still_owed:
                continue  # its stopped turn is handed back first, on the next retry
            reasons = await asyncio.to_thread(swarm_hold.take_pending, root, member)
            if only is not None and member not in only:
                continue
            # A member whose stopped turn was just continued carries on in that turn.
            if reasons and member not in continued:
                await self._deliver(
                    root, member, wake_text(reasons, self.board_paths.get(root, ""))
                )

    # ── the end (5.7) ──────────────────────────────────────────────────────

    async def expire(self, root: str) -> None:
        events = await self.events(root)
        await asyncio.to_thread(
            swarm_hold.add_reason, root, swarm_hold.REASON_EXPIRY, sb.member_sessions(events)
        )
        await self.finish(root, sb.STATE_EXPIRED, "the time limit was reached")

    async def finish(
        self,
        root: str,
        kind: str,
        reason: str,
        *,
        proposal: str | None = None,
        who: str = sb.KIRO_CREW,
        already: bool = False,
    ) -> bool:
        """Write the terminal event once, end running turns, close members, wake the facilitator."""
        async with self.lock(root):
            written = await self.call(root, sb.end_run, kind, reason, who=who, proposal=proposal)
        if written is None and not already:
            return False
        audit(root, kind, "ok", reason)
        self._hold_clear(root)
        ended_at = self.clock()
        # The cards open when the run ended, for the end wake (they close with it).
        self._end_waits[root] = [{**w, "ended_at": ended_at} for w in self.card_waits(root)]
        events = await self.events(root)
        settled = await self._end_cleanup(root, events)
        self._end_wake_pending.add(root)
        if settled:
            self._roots.discard(root)
            await self._wake_settled(root, kind)
        else:
            # Shown as finishing until every member is closed and the final spend is
            # on the board; the tick writes it and then wakes the facilitator.
            self.track(root)
        return True

    async def _wake_settled(self, root: str, kind: str) -> None:
        """Once an ended run is settled: wake the facilitator and re-arm the goal patrol."""
        if root not in self._end_wake_pending:
            return
        self._end_wake_pending.discard(root)
        self._goal_watch[sb.chat_of(root)] = 0.0
        waits = self._end_waits.pop(root, [])
        cards = "; ".join(
            f"{w['name']} was waiting on an approval card"
            + card_what(w)
            + f" for {int(w['ended_at'] - float(w['since']))} s when it ended"
            for w in waits
        )
        try:
            step_line = await self._plan_run_settled(root, kind)
        except Exception:
            logger.warning("swarm: plan step of %s not settled", root, exc_info=True)
            step_line = ""
        await self.wake_facilitator(
            root,
            f"the swarm run ended: {kind}"
            + (f". Unanswered cards at the end: {cards}" if cards else "")
            + (f". {step_line}" if step_line else ""),
            urgent=True,
        )
        if step_line:
            await self.plan_changed(sb.chat_of(root))  # closes the goal on its last step
        try:
            from kiro_crew.dashboard.handlers import swarm as swarm_routes

            await swarm_routes.arm_goal_patrol(self.state, root, "swarm-run-ended")
        except Exception:
            logger.debug("swarm: goal patrol re-arm failed for %s", root, exc_info=True)

    async def _end_cleanup(self, root: str, events: list[dict[str, Any]]) -> bool:
        """End an ended run's members; ``True`` once its final spend is on the board.

        The members are ended once; a later call only waits for the final settle.
        """
        if root in self._ended:
            if not await self._final_spend(root, events):
                return False
            self._ended.discard(root)
            self.budgets.pop(root, None)
            await self._write_manifest(root)
            return True
        rec = await asyncio.to_thread(swarm_hold.drop, root)
        if rec and (rec.get("owed") or rec.get("pending")):
            await self.call(
                root,
                sb.system,
                "dropped",
                owed=[o.get("member") for o in rec.get("owed") or []],
                pending=list((rec.get("pending") or {}).keys()),
                reason="not continued: run ended",
                when=lambda ev: not any(e.get("kind") == "dropped" for e in ev),
            )
        keys = sb.member_sessions(events)
        await self._drain(root, keys)
        open_left = False
        for row in sb.slots_of(events).values():
            if row["session"] and row["state"] in sb.BOUND_SLOT_STATES:
                if not await self._close_session(root, row["session"]):
                    open_left = True  # kept bound and indexed; the next tick tries again
                    continue
                await self.call(
                    root,
                    sb.transition,
                    row["slot"],
                    sb.SLOT_CLOSED,
                    expect=list(sb.BOUND_SLOT_STATES),
                    reason="run ended",
                )
        if open_left:
            return False
        for k in [k for k, r in self.index.items() if r == root]:
            self.index.pop(k, None)
        if not await self._final_spend(root, events):
            self._ended.add(root)
            return False
        self.budgets.pop(root, None)
        await self._write_manifest(root)
        return True

    async def settle_ended(self, root: str) -> None:
        """Write an ended run's final spend now, before the chat's next run opens."""
        if root not in self._ended:
            return
        events = await self.events(root)
        if sb.run_state(events) in sb.TERMINAL_STATES:
            await self._final_spend(root, events, now_ok=True)
        self._ended.discard(root)
        self.budgets.pop(root, None)

    async def _final_spend(
        self, root: str, events: list[dict[str, Any]], *, now_ok: bool = False
    ) -> bool:
        """Settle an ended run from the usage log once and record it (``spend``, final).

        The in-memory ledger ends with the run, so the board keeps the settled
        total and each slot's share; the panel reads it after the end and after a
        restart. Member turns ended by the end itself land within the grace.
        """
        if any(e.get("kind") == "spend" and e.get("final") for e in events):
            return True
        if not sb.start_event(events):
            return True
        # The event that ended the run: a terminal event, or research mode's passing
        # check (which accepts without one). Without it the wait never elapsed.
        end = next(
            (
                e
                for e in reversed(events)
                if e.get("kind") in sb.TERMINAL_STATES
                or (e.get("kind") == "check_result" and e.get("result") == "pass")
            ),
            None,
        )
        ended_at = float((end or {}).get("at") or self.clock())
        waited = self.clock() - ended_at
        running = any(
            getattr(self.state.get_slot(r["session"]), "running", False)
            for r in sb.slots_of(events).values()
            if r["session"]
        )
        if not now_ok and (
            waited < FINAL_SETTLE_DELAY_SECS or (running and waited < FINAL_SETTLE_GRACE_SECS)
        ):
            return False
        self.budgets.setdefault(root, _Budget(sb.brief_of(events) or {}))
        # Members only are summed, so a member turn that runs on past the end (a card
        # withdrawn at expiry) is the run's: no cut-off (e2e v5, Opus N18).
        await self._settle(root, events, force=True)
        ledger = self.budgets[root]
        names = {r["session"]: r["slot"] for r in sb.slots_of(events).values() if r["session"]}
        by = {
            (sb.FACILITATOR if key == sb.chat_of(root) else names.get(key, key)): round(v, 4)
            for key, v in ledger.settled_by.items()
        }
        # A member turn cut at the end with no usage row is booked at its last live
        # figure, flagged estimated: never 0 for a turn that ran (F1).
        unbilled = ledger.unbilled()
        estimated = _estimated_fields(unbilled, names, by)
        await self.call(
            root,
            sb.system,
            "spend",
            settled=round(ledger.settled + estimated.get("estimated", 0.0), 4),
            in_flight=0.0,
            by=by,
            final=True,
            **estimated,
            when=lambda ev: sb.run_state(ev) in sb.TERMINAL_STATES
            and not any(e.get("kind") == "spend" and e.get("final") for e in ev),
        )
        self._late_settle[root] = self.clock() + LATE_SETTLE_SECS
        return True

    async def _late_settle_tick(self) -> None:
        """Settle each ended run once more :data:`LATE_SETTLE_SECS` after its final
        spend: a member turn that billed after it is added to the run's settled total
        with a corrected final ``spend`` event (``late``), which the board, run.json and
        the chat total read (e2e v5, Opus N18)."""
        now = self.clock()
        for root, due in list(self._late_settle.items()):
            if now < due:
                continue
            self._late_settle.pop(root, None)
            try:
                events = await self.events(root)
                last = next(
                    (e for e in reversed(events) if e.get("kind") == "spend" and e.get("final")),
                    None,
                )
                if last is None or root in self.budgets:
                    continue
                self.budgets[root] = _Budget(sb.brief_of(events) or {})
                try:
                    await self._settle(root, events, force=True)
                    ledger = self.budgets[root]
                finally:
                    self.budgets.pop(root, None)
                # An estimated turn whose own row landed since is billed by that row.
                unbilled = [
                    u
                    for u in last.get("estimated_turns") or []
                    if not any(
                        float(u["start"]) <= t and (u.get("next") is None or t < float(u["next"]))
                        for t in ledger.stamps.get(str(u.get("session")), [])
                    )
                ]
                names = {
                    r["session"]: r["slot"] for r in sb.slots_of(events).values() if r["session"]
                }
                by = {names.get(k, k): round(v, 4) for k, v in ledger.settled_by.items()}
                estimated = _estimated_fields(unbilled, names, by)
                total = round(ledger.settled + estimated.get("estimated", 0.0), 4)
                if abs(total - float(last.get("settled") or 0.0)) <= 1e-6:
                    continue
                await self.call(
                    root,
                    sb.system,
                    "spend",
                    settled=total,
                    in_flight=0.0,
                    by=by,
                    final=True,
                    late=True,
                    **estimated,
                )
                swarm_mode.invalidate_daily(root)
                await self._write_manifest(root)
                audit(root, "late_spend", "ok", f"{last.get('settled')} -> {ledger.settled:g}")
            except Exception:
                logger.warning("swarm: late settle failed for %s", root, exc_info=True)

    async def _orphans(self, root: str, *, corrupt: bool) -> None:
        """A corrupt board: close any session this runtime knows it bound (5.3 Orphans)."""
        keys = {k for k, r in self.index.items() if r == root}
        if corrupt:
            # After a restart the index is empty: find the chat's member sessions by
            # their stamp (verified creator is this root, agent a member spec).
            stamped = set(swarm_mode.member_keys_of_root(self.state, sb.chat_of(root)))

            # The stamp names the chat, not the run: leave the sessions another run of
            # the chat binds on a board that still reads.
            def _others() -> set[str]:
                bound: set[str] = set()
                for other in sb.board_keys(root):
                    if other == root:
                        continue
                    try:
                        bound |= set(sb.member_sessions(sb.read_events(other)))
                    except sb.SwarmError:
                        continue
                return bound

            stamped -= await asyncio.to_thread(_others)
            keys |= stamped
        left = False
        for key in sorted(keys):
            if await self._close_session(root, key):
                self.index.pop(key, None)
            else:
                left = True
        if left:
            return  # the next tick tries the rest again
        self._roots.discard(root)
        await asyncio.to_thread(swarm_hold.drop, root)
        audit(root, "board_corrupt", "denied")

    async def _close_session(self, root: str, key: str) -> bool:
        """Close member session *key*; ``True`` once it is gone (or never was)."""
        if not key:
            return True
        slot = self.state.get_slot(key)
        if slot is None:
            self._close_failed.discard(key)
            return True
        try:
            from kiro_crew.dashboard.chat_handlers import close_slot

            await close_slot(self.state, slot, slot.key)
        except Exception:
            if key not in self._close_failed:
                logger.warning(
                    "swarm: closing %s failed; it will be tried again", key, exc_info=True
                )
            else:
                logger.debug("swarm: closing %s failed again", key, exc_info=True)
            self._close_failed.add(key)
            # Back off, so a session that will not close does not log every tick.
            self._close_retry_at[key] = self.clock() + DISPATCH_RETRY_SECS
            return False
        self._close_failed.discard(key)
        self._close_retry_at.pop(key, None)
        return True

    async def preview_off(self) -> None:
        """Rollback (section 8): stop every live board with ``preview_off``."""
        for root in sorted(self._roots):
            try:
                events = await self.events(root)
            except sb.BoardCorrupt:
                continue
            if sb.run_state(events) in sb.LIVE_STATES or sb.run_state(events) == sb.STATE_PROPOSED:
                await self.finish(
                    root,
                    sb.STATE_STOPPED,
                    "preview_off: the Swarm mode Feature Preview was turned off",
                )
            await asyncio.to_thread(swarm_hold.drop, root)
        self._roots.clear()
        self._ended.clear()
        self.budgets.clear()
        self.index.clear()
        self._wake_pending.clear()
        self._retire_pending.clear()


_RUNTIME: SwarmRuntime | None = None


def get(state: Any = None) -> SwarmRuntime | None:
    """The gateway's runtime; created on first call with *state*."""
    global _RUNTIME
    if _RUNTIME is None and state is not None:
        _RUNTIME = SwarmRuntime(state)
    return _RUNTIME


def reset_for_tests() -> None:
    global _RUNTIME
    _RUNTIME = None
    _MODEL_TURNS.clear()
    _SEEDED.clear()


#: Tool ids that write a file and take a ``path`` (kiro-cli and KAS spellings). A
#: delete is not among them: a member's own and shared folders are written, never
#: emptied, without the person.
MEMBER_WRITE_TOOLS: Final[frozenset[str]] = frozenset(
    {"fs_write", "fs_append", "str_replace", "create_file", "write_file", "edit_file"}
)


def run_index_rows(chat: str) -> list[dict[str, Any]]:
    """One row per run of *chat*: name, state, times, outcome, spend and its files.

    What the chat's ``notes/runs.json`` holds, so a worker (a report or Slack
    responder) can answer from one file. Blocking.
    """
    rows: list[dict[str, Any]] = []
    for key in sb.board_keys(chat):
        try:
            events = sb.read_events(key)
        except sb.SwarmError:
            rows.append({"run": sb.run_of(key), "state": "unreadable"})
            continue
        m = sb.manifest(key, events)
        files = (sb.start_event(events) or {}).get("files") or ""
        outcome = m.get("outcome") or {}
        rows.append(
            {
                "run": m["run"],
                "name": m.get("name", ""),
                "state": m.get("state"),
                "objective": (m.get("brief") or {}).get("objective", ""),
                "started_at": m.get("started_at"),
                "ended_at": m.get("ended_at"),
                "outcome": outcome,
                "final": _accepted_text(events, outcome),
                "spend": (m.get("spend") or {}).get("settled"),
                "budget": sb.budget_of(events),
                "run_json": str(Path(files) / sb.MANIFEST_FILE_NAME) if files else "",
                "shared": str(Path(files) / "shared") if files else "",
            }
        )
    return rows


def _accepted_text(events: list[dict[str, Any]], outcome: Any) -> str:
    """The text of the proposal the run ended accepted on, or ``""``."""
    pid = outcome.get("proposal") if isinstance(outcome, dict) else None
    if not pid:
        return ""
    proposals = sb.evaluate_proposals(events, time.time())
    if isinstance(proposals, dict):
        return str((proposals.get(pid) or {}).get("text", ""))
    return str(next((p.get("text", "") for p in proposals if p.get("id") == pid), ""))


def write_run_index(root: str, events: list[dict[str, Any]]) -> None:
    """Rewrite the chat's run index beside its run folders, when the run has one."""
    from kiro_crew import swarm_files

    files = (sb.start_event(events) or {}).get("files")
    if not isinstance(files, str) or not files or not Path(files).is_dir():
        return
    swarm_files.write_run_index(files, run_index_rows(sb.chat_of(root)))


def member_write_roots(key: str) -> tuple[str, str] | None:
    """``(own folder, shared folder)`` of the swarm member whose session is *key*, or
    ``None`` when no live board names it as a member or checker with run folders."""
    rt = get()
    if rt is None:
        return None
    root = rt.root_of_member(key)
    if not root:
        return None
    cached = rt._events.get(root)
    events = cached[1] if cached else []
    files = (sb.start_event(events) or {}).get("files")
    if not isinstance(files, str) or not files:
        return None
    sid = next((s for s, r in sb.slots_of(events).items() if r.get("session") == key), "")
    if not sid:
        return None
    from kiro_crew import swarm_files

    return str(swarm_files.member_dir(files, sid)), str(swarm_files.shared_dir(files))


def member_write_in_scope(slot: Any, tool: str, paths: list[str]) -> bool:
    """Whether a swarm member's write is to its own folder or its run's shared folder.

    Every path must resolve (links followed) inside one of the two, and the tool must
    be a file write (:data:`MEMBER_WRITE_TOOLS`). Such a write needs no approval card
    in any mode (e2e v1): the member spec's ``allowedPaths`` is not honoured on every
    backend, so the gateway answers it. Anything else asks as before.
    """
    if not paths or tool not in MEMBER_WRITE_TOOLS:
        return False
    if not swarm_mode.is_member_agent(str(getattr(slot, "agent", "") or "")):
        return False
    roots = member_write_roots(str(getattr(slot, "key", "") or ""))
    if roots is None:
        return False
    import os

    real = [os.path.realpath(r) for r in roots]
    for p in paths:
        if not isinstance(p, str) or not p or "\x00" in p:
            return False
        target = os.path.realpath(p if os.path.isabs(p) else os.path.join(roots[0], p))
        if not any(target == r or target.startswith(r + os.sep) for r in real):
            return False
    return True


#: Shell tools: a call that may write any path it names.
_SHELL_TOOLS: Final[frozenset[str]] = frozenset(
    {"execute_bash", "shell", "bash", "Bash", "execute", "terminal", "run_command", "execute_cmd"}
)
#: Posts ``swarm_publish`` approved and not yet sent: ``{poster session: intent}``.
#: One at a time per poster; the gate consumes it on the matching Slack call.
POST_INTENTS: dict[str, dict[str, str]] = {}
#: Each poster session's last ``swarm_publish`` outcome: ``("ok"|"refused", what)``. A
#: done report after a refusal did not post (e2e v10, GPT M6).
PUBLISH_OUTCOMES: dict[str, tuple[str, str]] = {}
#: ``artifacts.outcome`` values a worker uses to say the requested effect did not happen.
FAILED_OUTCOMES: Final[frozenset[str]] = frozenset(
    {"refused", "failed", "not_done", "blocked", "skipped"}
)
#: The Swarm mode agents whose sessions may not write the person's destinations.md
#: and may not post except through a poster's approved intent.
_SWARM_SESSION_AGENTS: Final[frozenset[str]] = frozenset(
    {
        swarm_mode.SWARM_AGENT,
        swarm_mode.SWARM_WORKER_AGENT,
        swarm_mode.SWARM_POSTER_AGENT,
        swarm_mode.SWARM_MAIL_READER_AGENT,
    }
)


def _is_swarm_session(slot: Any) -> bool:
    agent = str(getattr(slot, "agent", "") or "")
    return (
        agent in _SWARM_SESSION_AGENTS
        or swarm_mode.is_member_agent(agent)
        or agent.startswith(swarm_mode.RUN_MEMBER_PREFIX)
    )


def post_gate_refusal(
    slot: Any, server: str, tool: str, args: dict[str, Any], paths: list[str]
) -> str:
    """The Swarm mode posting and destinations rule for one tool call: the refusal, or
    ``""`` to let the call take the ordinary approval path (e2e v4).

    * A Swarm mode session (orchestrator, member, worker, poster, mail reader) never
      writes the chat's ``notes/destinations.md``: only the person does.
    * A post tool (:data:`swarm_mode.POSTER_TOOLS`) from any Swarm mode session but a
      poster is refused: members and workers do not post.
    * A poster's post is refused in dry run, and otherwise unless it is exactly the
      post ``swarm_publish`` approved (channel and text); a match is logged as sent.
    Every other session and call answers ``""`` with no other work.
    """
    if not _is_swarm_session(slot):
        return ""
    from kiro_crew import swarm_files

    writes = tool in MEMBER_WRITE_TOOLS or tool in _SHELL_TOOLS
    if writes and any(isinstance(p, str) and swarm_files.is_person_only(p) for p in paths):
        # A read (fs_read, grep) of the file is allowed: the orchestrator reads which
        # destinations the person listed. A shell call may write, so it is refused.
        return "notes/destinations.md is the person's own: Swarm mode sessions do not write it"
    if tool not in swarm_mode.POSTER_TOOLS or not server or server.startswith("kirocrew-"):
        return ""
    agent = str(getattr(slot, "agent", "") or "")
    if agent != swarm_mode.SWARM_POSTER_AGENT:
        return (
            "Swarm mode members and workers do not post: the orchestrator dispatches a "
            "poster worker for a listed destination"
        )
    key = str(getattr(slot, "key", "") or "")
    if swarm_mode.poster_dry_run():
        POST_INTENTS.pop(key, None)
        return (
            "dry run (agent.swarm_poster_dry_run): the post is in notes/posts.md; nothing is sent"
        )
    intent = POST_INTENTS.get(key)
    channel = str(args.get("channel") or args.get("channel_id") or args.get("channelId") or "")
    text = str(args.get("text") or args.get("message") or args.get("markdown_text") or "")
    if intent is None or channel != intent["destination"] or text.strip() != intent["text"].strip():
        return (
            "a poster sends only the post swarm_publish approved, to the same channel with "
            "the same text: call swarm_publish first"
        )
    POST_INTENTS.pop(key, None)
    try:
        swarm_files.append_post(
            intent["files"], key=intent["key"], destination=channel, mode="sent", text=text
        )
    except OSError:
        return "the post could not be logged to notes/posts.md, so it is not sent"
    return ""


def wakes_on_reports(conductor_key: str) -> bool:
    """Whether the Swarm runtime itself wakes *conductor_key* on its workers' reports
    (a watched Swarm mode chat): its work-ledger loop then skips the same push, so a
    report wakes the orchestrator once (internal ffac02c). ``False`` for every other
    board, Conductor mode's included."""
    rt = _RUNTIME
    if rt is None or not conductor_key:
        return False
    from kiro_crew import session_ledger

    want = session_ledger.ledger_key(conductor_key)
    return any(session_ledger.ledger_key(c) == want for c in rt._ledger_watch)


def plan_lock_key(chat: str) -> str:
    """The runtime lock that serializes *chat*'s ``notes/plan.json`` writes."""
    return f"plan:{chat}"


def watch_ledger_of(chat: str) -> None:
    """Have the gateway's runtime watch *chat*'s work ledger (a no-op before it runs)."""
    if _RUNTIME is not None:
        _RUNTIME.watch_ledger(chat)


def admit_turn(slot: Any) -> str:
    """The dispatch gate's call: ``""`` admits. Other chats pay one ``None`` check."""
    rt = _RUNTIME
    if rt is None or not rt.index:
        return ""
    return rt.admit_turn(slot)


def root_of_held(key: str) -> str:
    """The root of a held member *key* (for the owed-turn record)."""
    rt = _RUNTIME
    if rt is not None:
        root = rt.index.get(key)
        if root:
            return root
    return swarm_hold.root_of(key)


async def on_config_change(state: Any) -> None:
    """Config-watch callback: start the runtime when the preview turns on, roll back when off."""
    rt = get(state)
    if rt is None:
        return
    on = swarm_mode.preview_state()
    if on is None:
        return  # unreadable config: change nothing
    if on:
        if not rt.running:
            rt.start()
            await rt.reconcile_boot()
    else:
        await rt.preview_off()
        await rt.stop()


async def boot(state: Any) -> None:
    """Gateway start: start the runtime when the preview is on, and reconcile."""
    rt = get(state)
    if rt is None:
        return
    swarm_hold.ensure_loaded()
    if swarm_mode.preview_on():
        rt.start()
        await rt.reconcile_boot()
