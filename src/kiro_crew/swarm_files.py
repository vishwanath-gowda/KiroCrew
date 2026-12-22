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
import os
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
#: The run's board copy folder (``swarm_board_log.BOARD_DIR_NAME``), relative to the
#: member's own folder: no member writes it, whatever its approval mode.
BOARD_DIR_NAME: Final[str] = "board"
MEMBER_DENIED_SCOPES: Final[tuple[str, ...]] = (
    f"../../{BOARD_DIR_NAME}",
    f"../../{BOARD_DIR_NAME}/**",
)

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


#: The chat's operator notes, beside its run folders: a run index the gateway keeps,
#: and three files the orchestrator reads and its workers write (a Slack responder
#: or report worker answers from them).
NOTES_DIR_NAME: Final[str] = "notes"
RUN_INDEX_FILE_NAME: Final[str] = "runs.json"
NOTE_FILES: Final[dict[str, str]] = {
    "decisions.md": (
        "# Decisions\n\nOne line per decision, newest last: UTC date, what was decided, "
        "why, who decided, and the run or work item it came from.\n"
    ),
    "requests.md": (
        "# Requests\n\nOne entry per ask from a person: id (R-NNN), UTC date, who, the ask, "
        "status (open, in progress, answered, declined) and the answer or the run that "
        "answers it.\n"
    ),
    "permissions.md": (
        "# Permissions\n\nOne entry per access gap, deduplicated by account, resource and "
        "action: what it blocks, who can grant it, status.\n"
    ),
    "posts.md": (
        "# Posts\n\nOne line per post a poster worker made or would make (dry run): UTC "
        "date, mode, dedupe key, destination, text. Kiro Crew writes it.\n"
    ),
}


#: The person's posting allowlist and the posters' log (e2e v4). destinations.md is
#: the person's own: Kiro Crew creates it once and never rewrites it, and the gateway
#: refuses a Swarm mode session's write to it.
DESTINATIONS_FILE_NAME: Final[str] = "destinations.md"
POSTS_FILE_NAME: Final[str] = "posts.md"
REQUESTS_STATE_FILE_NAME: Final[str] = "requests.json"
DESTINATIONS_TEMPLATE: Final[str] = (
    "# Destinations\n\nWhere this chat's poster workers may post: one per line as "
    "`- slack:<channel id>` (a reply goes to a thread in a listed channel). Only you edit "
    "this file; the orchestrator, its workers and swarm members cannot. Nothing listed "
    "means nothing is posted.\n"
)
_DEST_RE = re.compile(r"^\s*[-*]\s*slack:\s*`?([A-Za-z0-9_-]{1,40})`?")


def read_destinations(run_root: Path | str) -> set[str]:
    """The Slack channel ids the person listed in the chat's destinations.md."""
    path = notes_dir(run_root) / DESTINATIONS_FILE_NAME
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return set()
    return {m.group(1) for line in text.splitlines() if (m := _DEST_RE.match(line))}


def posted_keys(run_root: Path | str) -> set[str]:
    """Every dedupe key in the chat's posts.md (sent, approved or dry run)."""
    path = notes_dir(run_root) / POSTS_FILE_NAME
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return set()
    return {m.group(1) for m in re.finditer(r"key=`([^`]{1,80})`", text)}


def append_post(run_root: Path | str, *, key: str, destination: str, mode: str, text: str) -> Path:
    """Log one post (``mode``: dry-run, approved, sent) to posts.md; its path."""
    import time

    folder = ensure_notes(run_root)
    path = folder / POSTS_FILE_NAME
    stamp = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
    body = " ".join(str(text).split())[:4000]
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(f"- {stamp} {mode} key=`{key}` to slack:{destination}: {body}\n")
    return path


def is_person_only(path: str) -> bool:
    """Whether *path* is a notes file only the person writes (destinations.md)."""
    p = Path(path)
    return p.name == DESTINATIONS_FILE_NAME and p.parent.name == NOTES_DIR_NAME


def notes_dir(run_root: Path | str) -> Path:
    """``<base>/swarm-runs/<chat>/notes``: the notes folder of *run_root*'s chat."""
    return Path(run_root).parent / NOTES_DIR_NAME


def ensure_notes(run_root: Path | str) -> Path:
    """Create the chat's notes folder and any note file it lacks; never overwrites."""
    folder = notes_dir(run_root)
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    for name, text in {**NOTE_FILES, DESTINATIONS_FILE_NAME: DESTINATIONS_TEMPLATE}.items():
        path = folder / name
        if not path.exists():
            try:
                with open(path, "x", encoding="utf-8") as fh:
                    fh.write(text)
            except FileExistsError:
                pass
    return folder


def append_decision(run_root: Path | str, line: str) -> Path:
    """Append one dated line to the chat's ``notes/decisions.md``; its path.

    The orchestrator has no file write: its decisions (each run's model, size and
    budget with the reason, and any line it records with ``swarm_status
    decision=...``) land here through Kiro Crew. One line, never a rewrite.
    """
    import time

    folder = ensure_notes(run_root)
    path = folder / "decisions.md"
    text = " ".join(str(line).split())[:2000]
    stamp = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(f"- {stamp} {text}\n")
    return path


def drop_lines(run_root: Path | str, name: str, marker: str) -> int:
    """Remove the lines holding *marker* from the notes file *name*, atomically; how
    many. For a line Kiro Crew owns (the final goal total), never a person's text."""
    import os

    path = notes_dir(run_root) / name
    try:
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    except OSError:
        return 0
    kept = [ln for ln in lines if marker not in ln]
    if len(kept) == len(lines):
        return 0
    tmp = path.with_name(f".{name}.tmp")
    tmp.write_text("".join(kept), encoding="utf-8")
    os.replace(tmp, path)
    return len(lines) - len(kept)


def write_run_index(run_root: Path | str, rows: list[dict[str, object]]) -> Path:
    """Write the chat's run index (``notes/runs.json``) atomically; its path."""
    import json

    folder = ensure_notes(run_root)
    path = folder / RUN_INDEX_FILE_NAME
    tmp = folder / f".{RUN_INDEX_FILE_NAME}.tmp"
    tmp.write_text(json.dumps({"runs": rows}, indent=2, default=str), encoding="utf-8")
    import os

    os.replace(tmp, path)
    return path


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


def delete_chat_files(chat: str, roots: list[str]) -> list[str]:
    """Remove *chat*'s run folders named on its boards; the paths removed.

    Only the Swarm panel's explicit purge calls this: a chat delete keeps its run
    folders. Only a path :func:`is_run_root` accepts for *chat* is removed, never
    through a link anywhere on its path, and the then-empty chat folder goes with them.
    """
    removed: list[str] = []
    parents: set[Path] = set()
    for raw in roots:
        p = Path(raw)
        if not is_run_root(p, chat) or p.is_symlink() or not p.is_dir():
            continue
        try:
            if p.resolve(strict=True) != p:
                continue  # a link in a parent directory: not ours to follow
        except OSError:
            continue
        try:
            # The run's board copy folder is left read-only (``swarm_board_log``):
            # open it to its owner first, or the files in it cannot be unlinked.
            board = p / "board"
            if board.is_dir() and not board.is_symlink():
                os.chmod(board, 0o755)
            shutil.rmtree(p)
        except OSError:
            logger.warning("swarm: run folder %s not removed", p, exc_info=True)
        if p.exists():
            continue  # reported as not removed: the evidence is still there
        removed.append(str(p))
        parents.add(p.parent)
    for parent in parents:
        try:
            parent.rmdir()
        except OSError:
            pass
    return removed


# ── read-only browsing (the Swarm panel's Files tab) ──────────────────────

#: A file the Files tab previews is cut at this many bytes, with a notice.
PREVIEW_CAP_BYTES: Final[int] = 1024 * 1024
#: Entries one listing returns at most; past it the listing says it was cut.
MAX_LIST_ENTRIES: Final[int] = 2000
#: Folder depth a listing walks below each top folder.
MAX_LIST_DEPTH: Final[int] = 8


class PathRefused(ValueError):
    """A path outside the run's folders (or otherwise not readable here)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _inside(root: Path, rel: str) -> Path:
    """*rel* under *root*, refusing every way out: absolute, ``..``, a link leaving it."""
    if not isinstance(rel, str) or not rel or "\x00" in rel:
        raise PathRefused("invalid_path", "a path relative to the run's folder is needed")
    if rel.startswith(("/", "\\", "~")) or (len(rel) > 1 and rel[1] == ":"):
        raise PathRefused("path_outside", "absolute paths are refused")
    parts = rel.replace("\\", "/").split("/")
    if any(p in ("..",) for p in parts):
        raise PathRefused("path_outside", "'..' is refused")
    if any(p.startswith(".") and p not in (".", "") for p in parts):
        # A member's .kiro/ (its session data) and other dot folders are not shown.
        raise PathRefused("path_hidden", "dot files and folders are not shown")
    top = parts[0]
    if top not in (SHARED_DIR_NAME, MEMBERS_DIR_NAME):
        raise PathRefused("path_outside", "only shared/ and members/ are readable")
    real_root = root.resolve()
    target = (root / "/".join(p for p in parts if p not in ("", "."))).resolve()
    if target != real_root and real_root not in target.parents:
        raise PathRefused("path_outside", "the path leads outside the run's folder")
    return target


def _entry(path: Path, root: Path) -> dict[str, object]:
    st = path.lstat()
    return {
        "name": path.name,
        "path": path.relative_to(root).as_posix(),
        "dir": path.is_dir() and not path.is_symlink(),
        "size": st.st_size,
        "mtime": st.st_mtime,
    }


def _walk(folder: Path, root: Path, real_root: Path, depth: int, budget: list[int]) -> list:
    """*folder*'s children (newest first); links that leave the run are left out."""
    out: list[dict[str, object]] = []
    try:
        children = list(folder.iterdir())
    except OSError:
        return out
    rows = []
    for child in children:
        if budget[0] <= 0:
            break
        if child.name.startswith("."):
            continue  # a member's .kiro/ session data and other dot entries
        try:
            if child.is_symlink():
                real = child.resolve()
                if real != real_root and real_root not in real.parents:
                    continue  # a link out of the run is never shown or followed
            row = _entry(child, root)
        except OSError:
            continue
        budget[0] -= 1
        if row["dir"] and depth < MAX_LIST_DEPTH:
            row["children"] = _walk(child, root, real_root, depth + 1, budget)
        rows.append(row)
    rows.sort(key=lambda r: (-float(r["mtime"]), str(r["name"])))  # type: ignore[arg-type]
    out.extend(rows)
    return out


def list_run(root: Path | str, slots: list[str]) -> dict[str, object]:
    """The run's ``shared/`` and each slot's own folder as trees, newest first."""
    base = Path(root)
    real_root = base.resolve() if base.exists() else base
    budget = [MAX_LIST_ENTRIES]

    def folder(path: Path) -> dict[str, object]:
        exists = path.is_dir() and not path.is_symlink()
        return {
            "path": path.relative_to(base).as_posix(),
            "abs": str(path),
            "exists": exists,
            "children": _walk(path, base, real_root, 1, budget) if exists else [],
        }

    out: dict[str, object] = {"root": str(base), "shared": folder(shared_dir(base))}
    out["members"] = {s: folder(member_dir(base, s)) for s in slots if _SLOT_RE.match(s)}
    out["truncated"] = budget[0] <= 0
    return out


def read_file(root: Path | str, rel: str, cap: int = PREVIEW_CAP_BYTES) -> dict[str, object]:
    """One file under the run's folders, up to *cap* bytes: text, or base64 for others."""
    import base64
    import mimetypes

    base = Path(root)
    target = _inside(base, rel)
    if not target.is_file():
        raise PathRefused("not_a_file", "no such file in the run's folders")
    size = target.stat().st_size
    with open(target, "rb") as fh:
        data = fh.read(cap)
    mime = mimetypes.guess_type(target.name)[0] or ""
    out: dict[str, object] = {
        "path": rel,
        "abs": str(base / rel),
        "size": size,
        "truncated": size > cap,
        "cap": cap,
        "mime": mime,
    }
    is_image = mime.startswith("image/")
    text = None
    if not is_image:
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            # A cut may split one character; a file that is text apart from that still is.
            try:
                text = data[: max(0, len(data) - 3)].decode("utf-8") if size > cap else None
            except UnicodeDecodeError:
                text = None
    if text is not None and "\x00" not in text:
        # A credential or presigned URL a member wrote is not shown in the preview.
        from kiro_crew.security.redaction import redact_credentials

        out.update(kind="text", text=redact_credentials(text)[0])
    elif is_image and size <= cap:
        out.update(kind="image", data=base64.b64encode(data).decode("ascii"))
    else:
        out.update(kind="binary")
    return out


def read_whole(root: Path | str, rel: str) -> tuple[Path, int]:
    """``(path, size)`` of a file to download whole, after the same path checks."""
    target = _inside(Path(root), rel)
    if not target.is_file():
        raise PathRefused("not_a_file", "no such file in the run's folders")
    return target, target.stat().st_size


# ── requests: what the goal waits on from a person (e2e v4) ─────────────


def read_requests(run_root: Path | str) -> list[dict[str, object]]:
    """Every request the orchestrator recorded for this chat, oldest first."""
    import json

    path = notes_dir(run_root) / REQUESTS_STATE_FILE_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []


def _write_requests(run_root: Path | str, rows: list[dict[str, object]]) -> None:
    import json
    import os

    folder = ensure_notes(run_root)
    path = folder / REQUESTS_STATE_FILE_NAME
    tmp = folder / f".{REQUESTS_STATE_FILE_NAME}.tmp"
    tmp.write_text(json.dumps(rows, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _requests_line(run_root: Path | str, text: str) -> None:
    import time

    folder = ensure_notes(run_root)
    stamp = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
    with open(folder / "requests.md", "a", encoding="utf-8") as fh:
        fh.write(f"- {stamp} {' '.join(text.split())[:2000]}\n")


def open_request(
    run_root: Path | str, *, what: str, owner: str, due: str, unblocks: str, now: float
) -> dict[str, object]:
    """Record a request (id ``R-NNN``) in requests.json and a line in requests.md."""
    rows = read_requests(run_root)
    row: dict[str, object] = {
        "id": f"R-{len(rows) + 1:03d}",
        "what": what,
        "owner": owner,
        "due": due,
        "unblocks": unblocks,
        "state": "open",
        "opened_at": now,
        "answer": "",
        "closed_at": None,
    }
    rows.append(row)
    _write_requests(run_root, rows)
    _requests_line(
        run_root,
        f"{row['id']} open: {what} (owner {owner}, due {due or 'none'}; unblocked by: "
        f"{unblocks})",
    )
    return row


def close_request(
    run_root: Path | str,
    request_id: str,
    *,
    answer: str,
    by: str,
    now: float,
    state: str = "answered",
) -> dict[str, object] | None:
    """Close open request *request_id* with *answer* (*state* ``answered``, or
    ``closed`` when the goal closed under it); the row, or ``None`` if not open."""
    rows = read_requests(run_root)
    for row in rows:
        if row.get("id") == request_id and row.get("state") == "open":
            row.update(state=state, answer=answer, closed_at=now, closed_by=by)
            _write_requests(run_root, rows)
            _requests_line(run_root, f"{request_id} {state} by {by}: {answer}")
            return row
    return None


# ── the goal's state and its remaining plan (e2e v6, GPT M2) ────────────

GOAL_FILE_NAME: Final[str] = "goal.json"
PLAN_FILE_NAME: Final[str] = "plan.md"


def read_goal(run_root: Path | str) -> dict[str, object]:
    """The chat's goal state: ``{"state": "open"|"closed", "at", "reason"?}``, ``{}``."""
    import json

    try:
        data = json.loads((notes_dir(run_root) / GOAL_FILE_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_goal(run_root: Path | str, state: str, at: float, **extra: object) -> None:
    """Record the goal's state (atomic)."""
    import json
    import os

    folder = ensure_notes(run_root)
    tmp = folder / f".{GOAL_FILE_NAME}.tmp"
    tmp.write_text(json.dumps({"state": state, "at": at, **extra}) + "\n", encoding="utf-8")
    os.replace(tmp, folder / GOAL_FILE_NAME)


def reopen_goal_after_close(run_root: Path | str, at: float) -> bool:
    """Mark a closed goal open again (the person's next ask is a new goal); whether it was."""
    goal = read_goal(run_root)
    if goal.get("state") != "closed":
        return False
    write_goal(run_root, "open", at, after_close=goal.get("at"))
    return True


def read_plan(run_root: Path | str) -> str:
    try:
        return (notes_dir(run_root) / PLAN_FILE_NAME).read_text(encoding="utf-8")
    except OSError:
        return ""


def write_plan(run_root: Path | str, text: str) -> Path:
    """Replace the chat's ``notes/plan.md``: the remaining steps the orchestrator keeps."""
    import os

    folder = ensure_notes(run_root)
    path = folder / PLAN_FILE_NAME
    tmp = folder / f".{PLAN_FILE_NAME}.tmp"
    tmp.write_text(text.strip()[:8000] + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path
