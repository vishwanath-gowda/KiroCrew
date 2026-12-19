"""The swarm hold: Swarm mode's own record of held members (RFC 5.4).

Pause all's record (``crew_pause``) is not touched; no swarm write goes into its
file. This module keeps one file, ``<data home>/swarms/holds.json``, written
atomically:

    {"swarm_holds": {<root>: {"members": [...], "reasons": {...}, "since": t,
                              "owed": [{"member": key, "started": n | null}],
                              "pending": {key: [reason, ...]}}}}

A member is held while any reason is present (``person``, ``budget``, ``expiry``).
The facilitator, the root, is never held by this record. Removing one reason never
removes another. A record is removed only when it has no reason, no owed member
and no pending wake. :func:`holds_slot` answers from an in-memory index of held
keys, loaded once and updated on every write, so a chat outside Swarm mode pays
one set lookup per check.

Every function that touches the file blocks; call it off the event loop, except
:func:`holds_slot` / :func:`holds_key`, which read memory only.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Final

logger = logging.getLogger(__name__)

HOLDS_FILE_NAME: Final[str] = "holds.json"
REASON_PERSON: Final[str] = "person"
REASON_BUDGET: Final[str] = "budget"
REASON_EXPIRY: Final[str] = "expiry"
REASONS: Final[frozenset[str]] = frozenset({REASON_PERSON, REASON_BUDGET, REASON_EXPIRY})

_lock = threading.RLock()
_held: set[str] = set()
_loaded_from: Path | None = None
_home_override: Path | None = None


def _path() -> Path:
    from kiro_crew import swarm_board

    return swarm_board.swarms_root(_home_override) / HOLDS_FILE_NAME


def set_home(home: Path | None) -> None:
    """Tests: point the hold file at *home* and drop the in-memory index."""
    global _home_override, _loaded_from, _last_good
    with _lock:
        _home_override = home
        _loaded_from = None
        _held.clear()
        _last_good = {}


#: The last hold set read whole: an unreadable file keeps it (fail closed), so a
#: corrupt ``holds.json`` does not release every Pause and budget hold.
_last_good: dict[str, Any] = {}


def _read() -> dict[str, Any]:
    global _last_good
    try:
        raw = json.loads(_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        _last_good = {}
        return {}
    except (OSError, ValueError):
        logger.warning("swarm hold file unreadable; keeping the last holds read", exc_info=True)
        return json.loads(json.dumps(_last_good))
    holds = raw.get("swarm_holds") if isinstance(raw, dict) else None
    if not isinstance(holds, dict):
        logger.warning("swarm hold file has no hold table; keeping the last holds read")
        return json.loads(json.dumps(_last_good))
    _last_good = json.loads(json.dumps(holds))
    return holds


def _reindex(holds: dict[str, Any]) -> None:
    _held.clear()
    for rec in holds.values():
        if isinstance(rec, dict) and rec.get("reasons"):
            _held.update(k for k in rec.get("members") or [] if isinstance(k, str))


def _write(holds: dict[str, Any]) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"swarm_holds": holds}, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)
    _reindex(holds)


def ensure_loaded() -> None:
    """Load the index from disk once (at boot, or after :func:`set_home`)."""
    global _loaded_from
    with _lock:
        path = _path()
        if _loaded_from == path:
            return
        _reindex(_read())
        _loaded_from = path


def holds_key(key: str) -> bool:
    """Whether session *key* is a held swarm member. Memory only."""
    return bool(key) and key in _held


def holds_slot(slot: Any) -> bool:
    """Whether live slot *slot* is a held swarm member. Memory only, false for any
    slot no swarm record names, so other chats are unchanged."""
    if not _held or slot is None:
        return False
    return getattr(slot, "key", "") in _held


def record(root: str) -> dict[str, Any] | None:
    """*root*'s hold record, or ``None``."""
    with _lock:
        rec = _read().get(root)
        return dict(rec) if isinstance(rec, dict) else None


def all_records() -> dict[str, Any]:
    """Every hold record (boot reconciliation)."""
    with _lock:
        return _read()


def add_reason(root: str, reason: str, members: list[str]) -> dict[str, Any]:
    """Add *reason* for *root*'s *members* (the member list is refreshed)."""
    if reason not in REASONS:
        raise ValueError(f"unknown hold reason {reason}")
    with _lock:
        ensure_loaded()
        holds = _read()
        rec = holds.get(root) if isinstance(holds.get(root), dict) else None
        if rec is None:
            rec = {"members": [], "reasons": {}, "since": time.time(), "owed": [], "pending": {}}
        rec["members"] = sorted(set(rec.get("members") or []) | set(members))
        rec.setdefault("reasons", {})[reason] = time.time()
        holds[root] = rec
        _write(holds)
        return dict(rec)


def set_members(root: str, members: list[str]) -> None:
    """Add newly bound members to an existing hold (a held run's new session)."""
    with _lock:
        holds = _read()
        rec = holds.get(root)
        if not isinstance(rec, dict):
            return
        rec["members"] = sorted(set(rec.get("members") or []) | set(members))
        _write(holds)


def remove_reason(root: str, reason: str, started: dict[str, int]) -> dict[str, Any] | None:
    """Remove *reason*; when it was the last, snapshot ``started`` for every owed
    member in the same write (step 1 of the release). Returns the record, or
    ``None`` when there was none."""
    with _lock:
        ensure_loaded()
        holds = _read()
        rec = holds.get(root)
        if not isinstance(rec, dict):
            return None
        rec.get("reasons", {}).pop(reason, None)
        if not rec.get("reasons"):
            for owed in rec.get("owed") or []:
                if owed.get("started") is None and owed.get("member") in started:
                    owed["started"] = started[owed["member"]]
        _settle(holds, root)
        _write(holds)
        return dict(rec)


def _settle(holds: dict[str, Any], root: str) -> None:
    rec = holds.get(root)
    if (
        isinstance(rec, dict)
        and not rec.get("reasons")
        and not rec.get("owed")
        and not rec.get("pending")
    ):
        holds.pop(root, None)


def owe_turn(root: str, member: str) -> bool:
    """Record *member*'s refused turn as owed (dispatch gate). ``True`` when held."""
    with _lock:
        holds = _read()
        rec = holds.get(root)
        if not isinstance(rec, dict) or not rec.get("reasons"):
            return False
        owed = rec.setdefault("owed", [])
        if not any(o.get("member") == member for o in owed):
            owed.append({"member": member, "started": None})
            _write(holds)
        return True


def paid(root: str, member: str) -> None:
    """*member*'s owed turn was handed back: drop it."""
    with _lock:
        holds = _read()
        rec = holds.get(root)
        if not isinstance(rec, dict):
            return
        rec["owed"] = [o for o in rec.get("owed") or [] if o.get("member") != member]
        _settle(holds, root)
        _write(holds)


def add_pending(root: str, member: str, reason: str) -> None:
    """Merge *reason* into *member*'s pending wake (a wake for a held member)."""
    with _lock:
        holds = _read()
        rec = holds.get(root)
        if not isinstance(rec, dict):
            return
        reasons = rec.setdefault("pending", {}).setdefault(member, [])
        if reason not in reasons:
            reasons.append(reason)
        _write(holds)


def take_pending(root: str, member: str) -> list[str]:
    """Remove and return *member*'s pending wake reasons (once it is queued)."""
    with _lock:
        holds = _read()
        rec = holds.get(root)
        if not isinstance(rec, dict):
            return []
        reasons = list((rec.get("pending") or {}).pop(member, []) or [])
        _settle(holds, root)
        _write(holds)
        return reasons


def root_of(key: str) -> str:
    """The root whose record names *key*, or ``""``."""
    with _lock:
        for root, rec in _read().items():
            if isinstance(rec, dict) and key in (rec.get("members") or []):
                return str(root)
    return ""


def drop(root: str) -> dict[str, Any] | None:
    """Remove *root*'s record whole (terminal state, preview off, chat delete).

    Returns what was dropped, so the caller records owed debts and pending wakes as
    "not continued: run ended".
    """
    with _lock:
        ensure_loaded()
        holds = _read()
        rec = holds.pop(root, None)
        if rec is not None:
            _write(holds)
        return rec if isinstance(rec, dict) else None
