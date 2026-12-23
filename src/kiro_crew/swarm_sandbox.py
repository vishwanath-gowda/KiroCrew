"""What a swarm member's sandbox hides and re-opens (handoff D3, D8; owner ruling R4).

A swarm member session runs with the person's whole home folder and Kiro Crew's
whole data home hidden. Only these come back, each a directory:

* writable: the member's own folder, the run's shared folder, and the member's own
  kiro-cli session folder (``<kiro home>/sessions/<sha256(cwd)[:16]>``);
* read-only: the run's board copy (``run-N/board``), the inputs its brief names, and
  what the agent runtime needs to start and work (:func:`_runtime_dirs`: its install
  and toolchain folders, its agent specs and settings, the MCP servers it starts);
  and, unless the run blocks AWS, the sign-in folders creds-agent and
  ``credential_process`` read, which the host file names (``aws_signin``);
* read-only files: ``~/.aws/config`` (R4), and the few gateway files Kiro Crew's own
  servers read to reach the gateway.

Everything else reads as an empty folder: other chats' and sessions' transcripts,
other runs and members, memory, logs, ``~/.aws/credentials``, the AWS CLI and SSO
caches and every other session's ``~/.sbox-session`` folder. A write there lands in
the sandbox's own throwaway stand-in, so a tool that writes a cache keeps working.

Fail closed: when the allowlist cannot be built (an unreadable board, a missing
folder, an error), the answer hides the home folder and the data home with
nothing re-opened, never "no masks". A spawn whose tier or host cannot apply masks
is refused by the launch tail (``acp.launch.resolve_session_masks``).

Only sessions on a swarm member spec are answered; every other session gets
``None`` and keeps exactly the masks it had (Conductor mode is unchanged).

A host may name more directories the agent runtime needs in
``<data home>/swarm-member-paths.json`` (``{"readonly": [...], "writable": [...],
"aws_signin": [...]}``, ``~`` expanded);
an entry that a protected path sits in or under is ignored, so the file can widen
the runtime's reach but never re-open what this module hides.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

logger = logging.getLogger(__name__)

#: The host file that names more runtime directories (see the module docstring).
EXTRA_PATHS_FILE: Final[str] = "swarm-member-paths.json"
#: Home-relative folders the agent runtime reads: toolchains, MCP server installs,
#: the kiro-cli user config, and the AWS sign-in material creds-agent and
#: ``credential_process`` read (R4). Missing ones are skipped.
HOME_READONLY: Final[tuple[str, ...]] = (
    ".local/bin",
    ".local/lib",
    ".local/share/mise",
    ".toolbox",
    ".aim",
    ".nvm",
    ".cargo/bin",
    ".rustup",
    "miniconda3",
)
#: Home-relative folders the agent runtime writes and that hold only the person's own
#: sign-in, never another session's content.
HOME_WRITABLE: Final[tuple[str, ...]] = (".local/share/kiro-cli",)
#: Kiro home (``KIRO_HOME``) folders kiro-cli and KAS read.
KIRO_READONLY: Final[tuple[str, ...]] = (
    "agents",
    "settings",
    "steering",
    "hooks",
    "enterprise-management",
)
#: Kiro home folders they write that hold no other session's content.
KIRO_WRITABLE: Final[tuple[str, ...]] = ("identities", "cache", "cloud-cache")
#: Data home folders Kiro Crew's own servers read to reach the gateway.
DATA_READONLY: Final[tuple[str, ...]] = ("kirocrew-bin", "mcp-gateway", "agent-ipc", "edition")
#: Data home files Kiro Crew's own servers read (exposed read-only).
DATA_FILES: Final[tuple[str, ...]] = ("config.json", "config.local.json")
#: Never re-opened, whatever the host file or a brief's inputs say: a path in or
#: above one of these is refused (data home and home relative).
PROTECTED_DATA: Final[tuple[str, ...]] = (
    "sessions",
    "swarms",
    "memory.db",
    "memory_index.db",
    "memory_stores",
    "workspace/memory",
    "workspace/knowledge",
    "logs",
    "crew-log",
    "ledger",
    "cron-store",
    "crons",
    "member-memory-bindings",
    "trust",
    "run",
    ".vault",
    "backups",
    "backup",
)
PROTECTED_KIRO: Final[tuple[str, ...]] = (
    "sessions",
    "session-index",
    "session-leases",
    "session-relationships",
    "logs",
)
PROTECTED_HOME: Final[tuple[str, ...]] = (
    ".aws",
    ".ssh",
    ".sbox-session",
    ".kube",
    ".gnupg",
    ".docker",
    ".config",
    ".git-credentials",
)


@dataclass(frozen=True)
class MemberPlace:
    """Where one member session works: its run's folder and its slot."""

    files: str
    slot: str
    inputs: tuple[str, ...] = ()
    block_aws: bool = False


@dataclass(frozen=True)
class MemberMasks:
    """The masks of one member session (``platform.interfaces.SessionMasks`` fields)."""

    hidden_dirs: tuple[str, ...]
    readonly_dirs: tuple[str, ...] = ()
    private_dirs: tuple[str, ...] = ()
    expose_files: tuple[str, ...] = ()


#: Member sessions being created, by the title the dispatcher gives them, so their
#: first (eager) spawn is masked before the board names the session.
_PENDING: dict[str, MemberPlace] = {}
_LOCK = threading.Lock()


def expect_member(title: str, place: MemberPlace) -> None:
    """Record that the session about to be created under *title* is a member at *place*."""
    with _LOCK:
        _PENDING[title] = place


def forget_member(title: str) -> None:
    with _LOCK:
        _PENDING.pop(title, None)


def _real(path: str | Path) -> str:
    return os.path.realpath(os.path.expanduser(str(path)))


def _within(path: str, parent: str) -> bool:
    return path == parent or path.startswith(parent.rstrip(os.sep) + os.sep)


def _homes() -> tuple[str, str, str]:
    from kiro_crew.config.paths import data_home, kiro_home

    return _real(Path.home()), _real(data_home()), _real(kiro_home())


def protected_paths() -> list[str]:
    """Every path a member never gets back (canonical spellings)."""
    home, data, kiro = _homes()
    out = [os.path.join(data, p) for p in PROTECTED_DATA]
    out += [os.path.join(kiro, p) for p in PROTECTED_KIRO]
    out += [os.path.join(home, p) for p in PROTECTED_HOME]
    return [_real(p) for p in out]


def input_refusal(path: str, files: str = "") -> str:
    """Why *path* may not be opened to members as an input, or ``""`` (handoff D8).

    Refused: a path that is not an existing folder; the home folder or the data home
    themselves; a path in or above anything :func:`protected_paths` names; and inside
    the data home's run folders, anything but an earlier run's ``shared`` or
    ``board`` folder, or a chat's ``deliverables``. Read through every link (the
    canonical spelling decides), so a link cannot reach around the rule.
    """
    real = _real(path)
    if not os.path.isdir(real):
        return f"input {path} is not an existing folder"
    home, data, kiro = _homes()
    if real in (home, data, kiro, os.sep):
        return f"input {path} is the whole home folder or data home"
    for guard in protected_paths():
        if _within(real, guard) or _within(guard, real):
            return f"input {path} holds or sits in a folder members never read ({guard})"
    runs = _real(os.path.join(data, "workspace", "swarm-runs"))
    if _within(real, runs) or _within(runs, real):
        rel = os.path.relpath(real, runs).split(os.sep) if _within(real, runs) else []
        own = _real(files) if files else ""
        allowed = (
            len(rel) >= 3 and rel[1].startswith("run-") and rel[2] in ("shared", "board")
        ) or (len(rel) >= 2 and rel[1] == "deliverables")
        if not allowed or (own and (_within(real, own) or _within(own, real))):
            return (
                f"input {path} is not an earlier run's shared or board folder or a "
                "deliverables folder"
            )
    return ""


def _session_buckets(cwd: str, kiro: str) -> list[str]:
    """The kiro-cli session folders a session started in *cwd* writes (both spellings)."""
    out: list[str] = []
    for spelling in dict.fromkeys((os.path.normpath(cwd), _real(cwd))):
        digest = hashlib.sha256(spelling.encode("utf-8")).hexdigest()[:16]
        out.append(os.path.join(kiro, "sessions", digest))
    return out


def _host_extra(data: str, key: str) -> list[str]:
    """The host file's *key* list (``~`` expanded); ``[]`` when absent or unreadable."""
    try:
        raw = json.loads((Path(data) / EXTRA_PATHS_FILE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        logger.warning("swarm sandbox: %s is unreadable; ignored", EXTRA_PATHS_FILE)
        return []
    value = raw.get(key) if isinstance(raw, dict) else None
    if not isinstance(value, list):
        return []
    return [os.path.expanduser(v) for v in value if isinstance(v, str)]


#: At most this many folders :func:`_import_roots` names.
IMPORT_ROOTS_MAX: Final[int] = 1024


def _import_roots() -> list[str]:
    """Folders this interpreter imports and loads libraries from, as real paths.

    Each ``sys.path`` and ``LD_LIBRARY_PATH`` folder, the folder each link inside one
    leads to, and every folder a link on the way sits in (:func:`_link_dirs`): a venv
    or a packaged runtime farm is a folder of links into a package cache, often
    through more links. Members run Kiro Crew's own MCP servers on this interpreter,
    so with those folders hidden Python found no standard library and the board
    server could not start (live check on the swarm host, after B1 made the masks
    apply). Protected paths still never reopen (:func:`_keep`), and a folder that
    is the home folder itself stays hidden. shortcut: capped at
    :data:`IMPORT_ROOTS_MAX`; a layout past it adds folders through the host file.
    """
    home, data, kiro = _homes()

    def usable(path: str) -> bool:
        # Never the data home or anything in it (the gateway's working folder, which
        # ``python -m`` puts on sys.path, is the data home's workspace), nor a folder
        # holding the home folder or the data home.
        return not any(_within(path, d) or _within(d, path) for d in (data, kiro)) and not (
            _within(home, path)
        )

    out: dict[str, None] = {}
    folders = [p for p in sys.path if p]
    folders += [p for p in os.environ.get("LD_LIBRARY_PATH", "").split(os.pathsep) if p]
    for folder in folders:
        if len(out) >= IMPORT_ROOTS_MAX:
            break
        real = _real(folder)
        if not os.path.isdir(real) or not usable(real):
            continue
        for d in (real, *_link_dirs(folder)):
            if usable(d):
                out[d] = None
        try:
            with os.scandir(real) as entries:
                for entry in entries:
                    if len(out) >= IMPORT_ROOTS_MAX:
                        break
                    if entry.is_symlink():
                        for d in (os.path.dirname(_real(entry.path)), *_link_dirs(entry.path)):
                            if usable(d):
                                out[d] = None
        except OSError:
            continue
    return list(out)


def _link_dirs(path: str, max_hops: int = 40) -> list[str]:
    """The real folders each link met while resolving *path* sits in.

    A path resolves only if every link on the way can be read, so each such folder
    must be visible too, not only where the path ends. Never raises.
    """
    out: list[str] = []
    rest = os.path.abspath(path).split(os.sep)
    here, hops = os.sep, 0
    while rest and hops <= max_hops:
        name = rest.pop(0)
        if name in ("", "."):
            continue
        if name == "..":
            here = os.path.dirname(here)
            continue
        step = os.path.join(here, name)
        try:
            link = os.readlink(step)
        except OSError:
            here = step  # not a link (or unreadable): walk on
            continue
        hops += 1
        out.append(here)
        if os.path.isabs(link):
            here = os.sep
        rest = link.split(os.sep) + rest
    return list(dict.fromkeys(out))


def _runtime_dirs(home: str, data: str, kiro: str) -> tuple[list[str], list[str]]:
    """``(read-only, writable)`` folders the agent runtime needs (existing ones only)."""
    readonly = [os.path.join(home, p) for p in HOME_READONLY]
    readonly += [os.path.join(kiro, p) for p in KIRO_READONLY]
    readonly += [os.path.join(data, p) for p in DATA_READONLY]
    writable = [os.path.join(home, p) for p in HOME_WRITABLE]
    writable += [os.path.join(kiro, p) for p in KIRO_WRITABLE]
    # Every PATH folder and the interpreter and package this gateway runs from.
    readonly += [p for p in os.environ.get("PATH", "").split(os.pathsep) if p]
    readonly += [sys.prefix, sys.base_prefix, str(Path(__file__).resolve().parent.parent)]
    readonly += _import_roots()
    try:
        from kiro_crew import agent as agent_mod

        readonly.append(str(agent_mod.kiro_agents_dir_path()))
    except Exception:
        logger.debug("swarm sandbox: agent spec folder not resolved", exc_info=True)
    try:
        from kiro_crew.sandbox_tiers import _resolved_install_root_targets

        readonly += list(_resolved_install_root_targets())
    except Exception:
        logger.debug("swarm sandbox: install roots not resolved", exc_info=True)
    return readonly + _host_extra(data, "readonly"), writable + _host_extra(data, "writable")


def _keep(paths: list[str], hidden: list[str], guards: list[str]) -> list[str]:
    """Existing folders strictly inside a hidden folder and clear of every guard."""
    out: list[str] = []
    for raw in paths:
        real = _real(raw)
        if not os.path.isdir(real):
            continue
        if not any(_within(real, h) and real != h for h in hidden):
            continue
        if any(_within(real, g) or _within(g, real) for g in guards):
            continue
        out.append(real)
    # The outermost read-only folder already covers what is inside it.
    out = list(dict.fromkeys(out))
    return [p for p in out if not any(p != q and _within(p, q) for q in out)]


def hide_everything() -> MemberMasks:
    """The fail-closed answer: the home folder and the data home, nothing re-opened."""
    home, data, kiro = _homes()
    hidden = [home]
    for extra in (data, kiro):
        if not _within(extra, home):
            hidden.append(extra)
    return MemberMasks(hidden_dirs=tuple(dict.fromkeys(hidden)))


def masks_for(place: MemberPlace, cwd: str = "") -> MemberMasks:
    """The masks of the member at *place* whose session starts in *cwd*. Raises on error."""
    home, data, kiro = _homes()
    hidden = list(hide_everything().hidden_dirs)
    files = _real(place.files)
    if not place.files or not os.path.isdir(files):
        raise FileNotFoundError(f"run folder {place.files!r} is missing")
    guards = protected_paths()
    # The run's own folders sit inside the data home's run folders, which a guard
    # never names; the member's own and the shared folder are writable, the board
    # read-only. Another member's folder or another run stays hidden.
    mine = os.path.join(files, "members", place.slot)
    shared = os.path.join(files, "shared")
    board = os.path.join(files, "board")
    for folder in (mine, shared, board):
        os.makedirs(folder, exist_ok=True)
    buckets = _session_buckets(cwd or mine, kiro)
    for b in buckets:
        os.makedirs(b, exist_ok=True)
    readonly, writable = _runtime_dirs(home, data, kiro)
    run_guards = [g for g in guards if not _within(files, g)]
    private = [_real(mine), _real(shared)] + [_real(b) for b in buckets]
    kept_rw = _keep(writable, hidden, guards) + private
    ro_candidates = readonly + [board] + [p for p in place.inputs if not input_refusal(p, files)]
    kept_ro = [
        p
        for p in _keep(ro_candidates, hidden, run_guards)
        if not any(_within(p, w) or _within(w, p) for w in kept_rw)
    ]
    expose = [os.path.join(data, f) for f in DATA_FILES]
    if not place.block_aws:
        expose.append(os.path.join(home, ".aws", "config"))  # R4: config stays readable
    expose = [_real(f) for f in expose if os.path.isfile(_real(f))]
    if not place.block_aws:
        signin = _keep(_host_extra(data, "aws_signin"), hidden, guards)
        kept_ro += [p for p in signin if not any(_within(p, w) or _within(w, p) for w in kept_rw)]
    return MemberMasks(
        hidden_dirs=tuple(hidden),
        readonly_dirs=tuple(kept_ro),
        private_dirs=tuple(dict.fromkeys(kept_rw)),
        expose_files=tuple(expose),
    )


def member_place(session_key: str) -> MemberPlace | None:
    """Where session *session_key* works when it is a swarm member, else ``None``.

    A session is a member when its chat runs on a swarm member spec. Such a session
    that no board or pending dispatch names, or whose board cannot be read, gets an
    empty place (``files=""``), which :func:`session_masks` hides everything from.
    Never raises.
    """
    try:
        from kiro_crew import swarm_mode
        from kiro_crew.dashboard import swarm_runtime as srt

        rt = srt._RUNTIME
        # The spawn identity carries the provider's key (``dashboard:<slot>``); the
        # slot table, the runtime index and the board name the bare slot (B1, smoke
        # on a256c83: masks were never applied because the prefixed key found no slot).
        session_key = (session_key or "").removeprefix("dashboard:")
        if rt is None or not session_key:
            return None
        slot = rt.state.get_slot(session_key)
        if slot is None or not swarm_mode.is_member_agent(getattr(slot, "agent", "")):
            return None
        title = str(getattr(slot, "title", "") or "")
        root = rt.index.get(session_key, "")
    except Exception:
        logger.debug("swarm sandbox: member lookup failed", exc_info=True)
        return None
    try:
        from kiro_crew import swarm_board as sb

        if root and root != session_key:
            events = sb.read_events(root)
            row = sb.slot_for_session(events, session_key)
            start = sb.start_event(events) or {}
            brief = sb.brief_of(events) or {}
            if row is not None and isinstance(start.get("files"), str):
                return MemberPlace(
                    files=start["files"],
                    slot=str(row["slot"]),
                    inputs=tuple(brief.get("inputs") or ()),
                    block_aws=bool(brief.get("block_aws")),
                )
        with _LOCK:
            pending = _PENDING.get(title)
        return pending or MemberPlace(files="", slot="")
    except Exception:
        logger.warning("swarm sandbox: member place not read; hiding all", exc_info=True)
        return MemberPlace(files="", slot="")


def session_masks(session_key: str, cwd: str = "") -> MemberMasks | None:
    """The masks of member session *session_key*, ``None`` for any other session.

    Fail closed: a member whose place cannot be read, or whose allowlist fails to
    build, gets :func:`hide_everything`. Blocking.
    """
    place = member_place(session_key)
    if place is None:
        return None
    if not place.files:
        return hide_everything()
    try:
        return masks_for(place, cwd)
    except Exception:
        logger.warning(
            "swarm sandbox: allowlist for %s not built; hiding all", session_key, exc_info=True
        )
        return hide_everything()


def describe(masks: MemberMasks) -> dict[str, Any]:
    """The masks as plain lists (tests and the audit row)."""
    return {
        "hidden": list(masks.hidden_dirs),
        "readonly": list(masks.readonly_dirs),
        "writable": list(masks.private_dirs),
        "files": list(masks.expose_files),
    }
