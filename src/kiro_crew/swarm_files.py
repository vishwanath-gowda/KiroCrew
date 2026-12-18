"""Swarm mode's files: each member's own folder and each run's shared folder.

A run's files live in the facilitator chat's workspace directory (the default
project directory chats run in, so a member's sandbox reaches it), at
``<workspace>/swarm-runs/<chat>/run-<N>/``:

* ``shared/`` -- one folder every member of the run reads and writes;
* ``members/<slot>/`` -- each member's own folder, its working directory.

The layout is fixed so a member spec can scope writes with two entries relative
to the member's working directory (``.`` and ``../../shared``, see
``swarm_agents``). The run's root is recorded on its ``start`` event, so a later
workspace change does not move a live run's files. Folders stay after the run
ends and are deleted with the chat.
"""

from __future__ import annotations

import logging
import re
import shutil
from pathlib import Path
from typing import Final

logger = logging.getLogger(__name__)

RUNS_DIR_NAME: Final[str] = "swarm-runs"
SHARED_DIR_NAME: Final[str] = "shared"
MEMBERS_DIR_NAME: Final[str] = "members"
#: The two write scopes a member spec grants, relative to the member's own folder.
MEMBER_WRITE_SCOPES: Final[tuple[str, ...]] = (".", f"../../{SHARED_DIR_NAME}")

_SAFE_RE: Final[re.Pattern[str]] = re.compile(r"[^A-Za-z0-9_.-]")
_RUN_RE: Final[re.Pattern[str]] = re.compile(r"^run-\d{1,6}$")
_SLOT_RE: Final[re.Pattern[str]] = re.compile(r"^[mc]\d{1,3}$")


def workspace_base(workspace: str | None) -> Path | None:
    """The workspace directory a chat in *workspace* runs in, or ``None`` when unusable."""
    from kiro_crew.config.loader_pipeline import default_project_dir

    base = default_project_dir(workspace or None)
    return Path(base) if base else None


def run_root(base: Path, chat: str, run: int) -> Path:
    """``<base>/swarm-runs/<chat>/run-<run>``."""
    return base / RUNS_DIR_NAME / _SAFE_RE.sub("_", chat) / f"run-{int(run)}"


def shared_dir(root: Path | str) -> Path:
    return Path(root) / SHARED_DIR_NAME


def member_dir(root: Path | str, slot: str) -> Path:
    if not _SLOT_RE.match(slot or ""):
        raise ValueError(f"not a swarm slot id: {slot!r}")
    return Path(root) / MEMBERS_DIR_NAME / slot


def ensure_member(root: Path | str, slot: str) -> tuple[Path, Path]:
    """Create (if needed) *slot*'s own folder and the run's shared folder."""
    mine = member_dir(root, slot)
    shared = shared_dir(root)
    for d in (shared, mine):
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
    return mine, shared


def is_run_root(path: Path | str, chat: str) -> bool:
    """Whether *path* is a run root this module made for *chat* (the delete guard)."""
    p = Path(path)
    return (
        p.is_absolute()
        and bool(_RUN_RE.match(p.name))
        and p.parent.name == _SAFE_RE.sub("_", chat)
        and p.parent.parent.name == RUNS_DIR_NAME
    )


def delete_chat_files(chat: str, roots: list[str]) -> int:
    """Remove *chat*'s run folders named on its boards; the count removed.

    Only a path :func:`is_run_root` accepts for *chat* is removed, never through a
    link, and the then-empty chat folder goes with them.
    """
    removed = 0
    parents: set[Path] = set()
    for raw in roots:
        p = Path(raw)
        if not is_run_root(p, chat) or p.is_symlink() or not p.is_dir():
            continue
        shutil.rmtree(p, ignore_errors=True)
        removed += 1
        parents.add(p.parent)
    for parent in parents:
        try:
            parent.rmdir()
        except OSError:
            pass
    return removed
