"""Swarm mode's board views: the readable board copy's publish, ``state.json``, the
member read and the section and change lists (handoff D1, D6, D7, Q5).

Pure folds over a board's events (``swarm_board``) plus the publish step
``swarm_board.append`` runs under the board lock; the file side is
``swarm_board_log``.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Final

from kiro_crew import swarm_board as sb
from kiro_crew import swarm_board_log as board_log

logger = logging.getLogger(__name__)


def _board_folder(events: list[dict[str, Any]]) -> Path | None:
    """The run's board copy folder, fixed by its ``start`` event (``<files>/board``)."""
    start = sb.start_event(events) or {}
    files = start.get("files")
    return board_log.board_dir(files) if isinstance(files, str) and files else None


def publish_copy(path: Path, events: list[dict[str, Any]], now: float) -> bool:
    """Publish the readable copy of the board at *path* (under its lock); restored?

    Done before the append returns, so a wake queued after it never points at a
    line the copy lacks. A copy that cannot be written is logged and never refuses
    the board write: the authoritative log is the record.
    """
    folder = _board_folder(events)
    if folder is None:
        return False
    try:
        changed, restored = board_log.publish_log(path, folder)
        if changed or not board_log.state_current(folder):
            board_log.publish_state(folder, state_doc(events, now))
        return restored
    except OSError:
        logger.warning("swarm board %s: readable copy not written", path, exc_info=True)
        return False


def publish_board(root_key: str, now: float, *, home: Path | None = None) -> str:
    """Re-check run *root_key*'s readable copy and repair it; its log path or ``""``.

    Cheap when nothing changed (two ``stat`` calls). A copy found changed is rewritten
    from the authoritative log and a ``board_copy_restored`` event is written.
    """
    path = sb.events_path(root_key, home)
    folder = _cached_folder(root_key, path)
    if folder is None:
        return ""
    if board_log.log_current(folder, path) and board_log.state_current(folder):
        return str(folder / board_log.LOG_FILE_NAME)
    with sb._locked(path):
        events = sb._read_path(path)
        if publish_copy(path, events, now):
            seq = (events[-1]["seq"] + 1) if events else 1
            ev = {"kind": "board_copy_restored", "who": sb.KIRO_CREW, "v": sb.SCHEMA_VERSION}
            full = {**ev, "seq": seq, "at": now}
            sb._write_line(path, full)
            events.append(full)
            publish_copy(path, events, now)
            logger.warning("swarm board %s: readable copy was changed; restored", path)
    return str(folder / board_log.LOG_FILE_NAME)


#: ``{events path: board copy folder}`` once a run has started (the folder is fixed).
_FOLDERS: dict[str, Path] = {}


def _cached_folder(root_key: str, path: Path) -> Path | None:
    hit = _FOLDERS.get(str(path))
    if hit is not None:
        return hit
    try:
        folder = _board_folder(sb._read_path(path))
    except sb.SwarmError:
        return None
    if folder is not None:
        _FOLDERS[str(path)] = folder
    return folder


def board_paths(events: list[dict[str, Any]]) -> dict[str, str]:
    """``{"log", "state"}``: where a run's readable copy is, ``{}`` before Start."""
    folder = _board_folder(events)
    if folder is None:
        return {}
    return {
        "log": str(folder / board_log.LOG_FILE_NAME),
        "state": str(folder / board_log.STATE_FILE_NAME),
    }


#: The largest ``state.json`` Kiro Crew writes; longer lists lose their oldest entries.
STATE_MAX_CHARS: Final[int] = 32_000


def state_doc(events: list[dict[str, Any]], now: float) -> dict[str, Any]:
    """The run's current state as ``state.json`` holds it: Kiro Crew's facts and ids.

    Lists are newest first. ``deadline_at`` is absolute: a reader computes the time
    left itself, so the file is never stale while nothing is written. Free text
    (posts, findings, check reasons, asks) stays in the log; each entry names the
    seq of the line that holds it.
    """
    brief = sb.brief_of(events) or {}
    start = sb.start_event(events) or {}
    state = sb.run_state(events, now)
    names = sb.names_of(events)
    proposals: list[dict[str, Any]] = []
    seq_of = {str(e.get("proposal")): e.get("seq") for e in events if e.get("kind") == "propose"}
    for pid, row in sb.evaluate_proposals(events, now).items():
        proposals.append(
            {
                "proposal": pid,
                "seq": seq_of.get(pid),
                "by": row.get("by"),
                "status": row.get("status"),
                "endorsements": len(row.get("counted_endorsers") or []),
                "need_majority": row.get("need_majority"),
                "need_quiet": row.get("need_quiet"),
                "quiet_deadline_at": row.get("quiet_deadline"),
                "open_challenges": len(row.get("open_challenges") or []),
                "voters": len(row.get("live_voters") or []),
                "verdict": row.get("verdict") or "",
            }
        )
    checks = [
        {
            "seq": e.get("seq"),
            "proposal": e.get("proposal"),
            "verification": e.get("verification"),
            "result": e.get("result", e.get("kind")),
        }
        for e in events
        if e.get("kind") in ("check_result", "unverified")
    ]
    asks = [{"seq": e.get("seq"), "who": e.get("who")} for e in events if e.get("kind") == "ask"]
    notes = [{"seq": e.get("seq")} for e in events if e.get("kind") == "note"]
    spend = next((e for e in reversed(events) if e.get("kind") == "spend"), {})
    members = {
        sid: {"name": names.get(sid, ""), "role": row["role"], "state": row["state"]}
        for sid, row in sb.slots_of(events).items()
    }
    doc: dict[str, Any] = {
        "v": sb.SCHEMA_VERSION,
        "seq": events[-1]["seq"] if events else 0,
        "written_at": now,
        "name": brief.get("name") or "",
        "state": state,
        "style": brief.get("style") or sb.STYLE_FREE,
        "started_at": start.get("at"),
        "deadline_at": sb.deadline_of(events),
        "budget": {
            "credits": sb.budget_of(events),
            "settled": spend.get("settled"),
            "in_flight": spend.get("in_flight"),
            "spend_seq": spend.get("seq"),
        },
        "members": members,
        "check_open": sb.open_check(events),
        "proposals": proposals[::-1],
        "checks": checks[::-1],
        "asks": asks[::-1],
        "notes": notes[::-1],
    }
    if board_log.size_of(doc) > STATE_MAX_CHARS:
        tail = board_log.fit(
            {k: doc[k][::-1] for k in ("notes", "asks", "checks", "proposals")},
            STATE_MAX_CHARS
            - board_log.size_of({**doc, "proposals": [], "checks": [], "asks": [], "notes": []}),
            ["notes", "asks", "checks", "proposals"],
        )
        for k in ("notes", "asks", "checks", "proposals"):
            doc[k] = list(tail.get(k) or [])[::-1]
        doc["trimmed"] = tail.get("trimmed") or {}
    return doc


#: The board sections a read may ask for, one at a time (``section=...``).
SECTIONS: Final[tuple[str, ...]] = (
    "threads",
    "findings",
    "proposals",
    "checks",
    "asks",
    "notes",
    "cite_reads",
    "recruits",
    "refusals",
)
#: The longest board reply Kiro Crew sends: under the agent's 30,000-character tool
#: output cap, so a read is never saved to a file or cut mid-JSON (handoff P1).
READ_REPLY_CHARS: Final[int] = 28_000


def section_items(view: dict[str, Any], section: str, since: int = 0) -> list[dict[str, Any]]:
    """Section *section* of a :func:`sb.board_view`, only what is newer than seq *since*.

    A thread keeps only its posts past *since* (dropped when none is), a finding only
    its versions past it. Oldest first.
    """
    if section not in SECTIONS:
        raise sb.SwarmError("invalid_value", f"section must be one of {', '.join(SECTIONS)}")
    rows = list(view.get(section) or [])
    if not since:
        return rows
    out: list[dict[str, Any]] = []
    for row in rows:
        if section == "threads":
            posts = [p for p in row.get("posts") or [] if int(p.get("seq") or 0) > since]
            if posts:
                out.append({**row, "posts": posts})
        elif section == "findings":
            vers = [v for v in row.get("versions") or [] if int(v.get("seq") or 0) > since]
            if vers:
                out.append({**row, "versions": vers})
        elif int(row.get("seq") or since + 1) > since:
            out.append(row)
    return out


def event_line(ev: dict[str, Any], names: dict[str, str]) -> str:
    """One board event as a short line of Kiro Crew's words and ids: ``#12 post by ada``."""
    kind = str(ev.get("kind") or "")
    who = sb._display(names, ev.get("who"))
    ref = next(
        (
            f"{k} {ev[k]}"
            for k in ("thread", "finding", "proposal", "slot")
            if isinstance(ev.get(k), (str, int)) and ev.get(k) != ""
        ),
        "",
    )
    extra = f" {ev['result']}" if kind in ("check", "check_result") and ev.get("result") else ""
    return " ".join(x for x in (f"#{ev.get('seq')}", kind, f"by {who}", ref) if x) + extra


#: Changes a member read lists at most (newest kept; the count of the rest is said).
MEMBER_CHANGES_MAX: Final[int] = 40


def member_view(
    events: list[dict[str, Any]],
    slot: str,
    upto: int,
    now: float,
    *,
    section: str = "",
    since: int = 0,
) -> dict[str, Any]:
    """What a member's ``swarm_read`` returns: the run state and what changed for it
    since its read mark *upto*, small enough for every wake (handoff D1, traffic bar).

    The board itself is read from the run's board log copy (``board.log``), the full
    record with every event; nothing here repeats the whole board. *section* returns
    one board section (newer than *since*) instead, fitted to one reply.
    """
    names = sb.names_of(events)
    row = sb.slots_of(events).get(slot) or {}
    changes = sb.changes_for(events, slot, upto)
    newest = int(events[-1]["seq"]) if events else 0
    state_now = sb.run_state(events, now)
    budget_now = sb.budget_of(events)
    start = sb.start_event(events) or {}
    files = start.get("files") if isinstance(start.get("files"), str) else ""
    dropped = max(0, len(changes) - MEMBER_CHANGES_MAX)
    reply: dict[str, Any] = {
        # The run's state now: what a member acts on. Older budget_reached entries in
        # the log or changes are history after a raise.
        "run_state": (
            "held at its budget (budget_reached): stop spending until the person raises it"
            if state_now == sb.STATE_BUDGET
            else state_now
        )
        + (f"; budget {budget_now:g} credits" if budget_now is not None else ""),
        "you": names.get(slot) or slot,
        "role": row.get("role", sb.ROLE_MEMBER),
        "your_folder": f"{files}/members/{slot}" if files else "",
        "shared_folder": f"{files}/shared" if files else "",
        "board": {**board_paths(events), "newest_seq": newest},
        "changes": changes[dropped:],
        **({"changes_left_out": dropped} if dropped else {}),
    }
    if section:
        items = section_items(sb.board_view(events, now), section, since)
        fitted = board_log.fit(
            {**reply, "section": section, "since": since, "items": items},
            READ_REPLY_CHARS,
            ["items"],
        )
        if fitted.get("trimmed"):
            fitted["next"] = (
                "older entries were left out; read them from the board log, or call again "
                "with a larger since"
            )
        return fitted
    reply["state"] = state_doc(events, now)
    reply["next"] = (
        "Read the new lines of the board log (each line is one event; line N is seq N), "
        "or call swarm_read section=<threads|findings|proposals|checks|asks|notes> since=N."
    )
    return reply


#: Event kinds a facilitator's change list leaves out: bookkeeping, not news.
_QUIET_KINDS: Final[frozenset[str]] = frozenset({"spend", "named", "read", "slot"})


def changes_since(
    events: list[dict[str, Any]], upto: int, limit: int = 60
) -> tuple[list[str], int]:
    """Every event after seq *upto* as :func:`event_line` lines, newest *limit* of them;
    ``(lines oldest first, how many older ones were left out)``."""
    names = sb.names_of(events)
    lines = [
        event_line(e, names)
        for e in events
        if int(e.get("seq") or 0) > upto and e.get("kind") not in _QUIET_KINDS
    ]
    dropped = max(0, len(lines) - limit)
    return lines[dropped:], dropped
