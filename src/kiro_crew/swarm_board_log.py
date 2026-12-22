"""Swarm mode's readable board copy: ``<run folder>/board/{events.jsonl,state.json}``.

Kiro Crew keeps each run's authoritative event log in its data home
(``swarm_board``). Members and the orchestrator read the board from a copy in the
run's folder instead, with ordinary file reads, so no read is cut at the tool
output cap (handoff D1, owner ruling R2). This module owns the file side of that
copy; ``swarm_board`` decides when to publish it, under the board lock.

* ``events.jsonl`` is a byte copy of the authoritative log, every event included
  (``spend`` too), so line N is the event with ``seq`` N.
* ``state.json`` is the run's current state (``swarm_board.state_doc``), rewritten
  whole on every publish.

Only Kiro Crew writes them. Until the OS sandbox re-opens the folder read-only for
members (gate 2), the copy is protected by what is available now: both files are
mode 0444 and the folder 0555, members' ``fs_write`` names the folder in
``deniedPaths`` (``swarm_agents``), and every publish compares the copy with the
identity Kiro Crew recorded after its own last write and rewrites it from the
authoritative log when they differ. What still allows tampering: an open member's
shell can ``chmod`` the folder back and edit the copy; the rules never read it
(they fold the authoritative log), and the next publish (each board write and each
second of a live run's tick) restores it and records ``board_copy_restored``.

Every function blocks; call it off the event loop.
"""

from __future__ import annotations

import json
import logging
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Final

logger = logging.getLogger(__name__)

BOARD_DIR_NAME: Final[str] = "board"
LOG_FILE_NAME: Final[str] = "events.jsonl"
STATE_FILE_NAME: Final[str] = "state.json"
#: Modes Kiro Crew leaves the copy in: read-only for everyone, the owner included,
#: so a write tool that cannot ``chmod`` fails.
FILE_MODE: Final[int] = 0o444
DIR_MODE: Final[int] = 0o555
_WRITABLE_DIR_MODE: Final[int] = 0o755
_WRITABLE_FILE_MODE: Final[int] = 0o644
_POSIX: Final[bool] = os.name != "nt"

#: ``{copy path: (inode, size, mtime_ns)}`` after Kiro Crew's own last write of it.
_RECORDED: dict[str, tuple[int, int, int]] = {}


def board_dir(files_root: str) -> Path:
    """The run's board folder inside its run folder (``<files>/board``)."""
    return Path(files_root) / BOARD_DIR_NAME


def _identity(path: Path) -> tuple[int, int, int] | None:
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    return (st.st_ino, st.st_size, st.st_mtime_ns)


@contextmanager
def _writable(folder: Path) -> Iterator[None]:
    """Open *folder* for Kiro Crew's own write, and close it to read-only after."""
    folder.mkdir(parents=True, exist_ok=True)
    if _POSIX:
        os.chmod(folder, _WRITABLE_DIR_MODE)
    try:
        yield
    finally:
        if _POSIX:
            try:
                os.chmod(folder, DIR_MODE)
            except OSError:
                logger.debug("swarm board copy: %s not set read-only", folder, exc_info=True)


def _finish(path: Path) -> None:
    if _POSIX:
        os.chmod(path, FILE_MODE)
    ident = _identity(path)
    if ident is not None:
        _RECORDED[str(path)] = ident


def _replace(path: Path, data: bytes) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)
    _finish(path)


def publish_log(source: Path, folder: Path) -> tuple[bool, bool]:
    """Bring ``folder/events.jsonl`` level with *source*; ``(changed, restored)``.

    When the copy is what Kiro Crew last wrote and shorter than *source*, only the
    new bytes are appended. Otherwise (missing, edited, cut, replaced, longer) it is
    rewritten whole; ``restored`` says a copy Kiro Crew had written was found changed.
    """
    path = folder / LOG_FILE_NAME
    try:
        raw = source.read_bytes()
    except FileNotFoundError:
        raw = b""
    raw = raw[: raw.rfind(b"\n") + 1] if raw and not raw.endswith(b"\n") else raw
    ident = _identity(path)
    recorded = _RECORDED.get(str(path))
    ours = ident is not None and recorded == ident
    if ours and ident is not None and ident[1] == len(raw):
        return False, False
    with _writable(folder):
        if ours and ident is not None and ident[1] < len(raw):
            if _POSIX:
                os.chmod(path, _WRITABLE_FILE_MODE)
            fd = os.open(path, os.O_WRONLY | os.O_APPEND)
            try:
                view = memoryview(raw[ident[1] :])
                while view:
                    view = view[os.write(fd, view) :]
            finally:
                os.close(fd)
            _finish(path)
            return True, False
        restored = ident is not None and recorded is not None
        if ident is not None and recorded is None:
            # A copy this process never wrote (a gateway restart): rewritten whole,
            # and counted restored only when its bytes differ from the log's.
            try:
                restored = path.read_bytes() != raw
            except OSError:
                restored = True
        _replace(path, raw)
        return True, restored


def state_current(folder: Path) -> bool:
    """True when ``state.json`` is still the file Kiro Crew last wrote."""
    path = folder / STATE_FILE_NAME
    ident = _identity(path)
    return ident is not None and _RECORDED.get(str(path)) == ident


def publish_state(folder: Path, doc: dict[str, Any]) -> None:
    """Write ``folder/state.json`` whole (atomic replace), read-only."""
    data = (json.dumps(doc, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    with _writable(folder):
        _replace(folder / STATE_FILE_NAME, data)


def log_current(folder: Path, source: Path) -> bool:
    """True when the copy is Kiro Crew's own last write and as long as *source*."""
    path = folder / LOG_FILE_NAME
    ident = _identity(path)
    if ident is None or _RECORDED.get(str(path)) != ident:
        return False
    try:
        size = source.stat().st_size
    except FileNotFoundError:
        size = 0
    return ident[1] == size


def is_read_only(path: Path) -> bool:
    """True when *path* has no write bit (what Kiro Crew leaves on the copy)."""
    try:
        return not (path.stat().st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
    except FileNotFoundError:
        return False


def forget(path: str | Path) -> None:
    """Drop Kiro Crew's record of a copy (tests, and a deleted run folder)."""
    _RECORDED.pop(str(path), None)


# ── fitting a reply under the tool output cap ─────────────────────────────


def size_of(value: Any) -> int:
    """The length of *value* as the tool reply serializes it."""
    return len(json.dumps(value, ensure_ascii=False, indent=2))


def fit(view: dict[str, Any], limit: int, order: list[str]) -> dict[str, Any]:
    """*view* with its list fields cut, oldest entries first, until it fits *limit*.

    *order* names the list keys in the order they give up entries. Each list is
    assumed oldest first; entries are dropped from its front. The reply always stays
    valid JSON and says what was dropped under ``trimmed`` (key: count).
    """
    out = dict(view)
    trimmed: dict[str, int] = {}
    if size_of(out) <= limit:
        return out
    for key in order:
        items = out.get(key)
        if not isinstance(items, list) or not items:
            continue
        items = list(items)
        while items and size_of({**out, key: items, "trimmed": trimmed}) > limit:
            # Halve the overshoot at a time, so a long list does not cost one dump per item.
            over = size_of({**out, key: items}) - limit
            per = max(1, size_of(items) // max(1, len(items)))
            drop = max(1, min(len(items), over // per // 2 or 1))
            items = items[drop:]
            trimmed[key] = trimmed.get(key, 0) + drop
        out[key] = items
        if size_of({**out, "trimmed": trimmed}) <= limit:
            break
    out["trimmed"] = trimmed
    return out
