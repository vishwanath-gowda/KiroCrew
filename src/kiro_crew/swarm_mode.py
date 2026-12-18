"""Swarm mode classification: which chats are Swarm mode roots (RFC 5.1).

Swarm mode is its own chat mode beside Conductor mode. A chat is a Swarm mode root
when it runs the facilitator agent, ``kirocrew-swarm``, in the template namespace,
was not created by another session, and is not app-owned, remote or temporary.
Nothing here reads or changes ``crew_mode.CONDUCTOR_TEMPLATES``,
``crew_mode.conductor_agents()`` or any Conductor mode predicate: the facilitator is
in none of them, so a Swarm mode chat is not a Conductor mode root to that code.

This module is a leaf: it imports only ``agent_files`` at module load.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from kiro_crew.agent_files import (
    SWARM_AGENT_FILENAME,
    SWARM_MEMBER_OPEN_AGENT_FILENAME,
    SWARM_MEMBER_READ_AGENT_FILENAME,
)

#: The facilitator agent a Swarm mode chat runs on.
SWARM_AGENT: Final[str] = SWARM_AGENT_FILENAME.removesuffix(".json")
#: The two member specs (5.10) and the research-mode checker's (the read-only one).
SWARM_MEMBER_READ_AGENT: Final[str] = SWARM_MEMBER_READ_AGENT_FILENAME.removesuffix(".json")
SWARM_MEMBER_OPEN_AGENT: Final[str] = SWARM_MEMBER_OPEN_AGENT_FILENAME.removesuffix(".json")

#: Swarm mode's own template set: the facilitator.
SWARM_TEMPLATES: Final[frozenset[str]] = frozenset({SWARM_AGENT})
#: Every agent Swarm mode installs; a normal chat's picker leaves all of them out
#: (the catalog's ``swarm_agents`` field).
SWARM_AGENTS: Final[frozenset[str]] = frozenset(
    {SWARM_AGENT, SWARM_MEMBER_READ_AGENT, SWARM_MEMBER_OPEN_AGENT}
)

#: The slot payload field the switch stamps (``swarm_mode_stamp``).
STAMP_FIELD: Final[str] = "swarm_mode_agent"
#: The Feature Preview that shows the Swarm chip and opens the swarm routes.
PREVIEW_NAME: Final[str] = "swarm_mode"


def swarm_mode_stamp(agent: object, agent_kind: object) -> str:
    """The stamp a switch onto *agent* records: the facilitator's name, else ``""``."""
    if agent_kind == "member" or not isinstance(agent, str):
        return ""
    return agent if agent in SWARM_TEMPLATES else ""


def runs_swarm_mode(agent: object, agent_kind: object, mode: object = "") -> bool:
    """Whether a session on *agent* (in namespace *agent_kind*) runs Swarm mode."""
    if agent_kind == "member" or mode == "member" or not isinstance(agent, str):
        return False
    return agent in SWARM_TEMPLATES


def row_is_swarm_root(row: Mapping[str, Any]) -> bool:
    """Whether slot payload *row* is a Swarm mode root (no creator, persistent, local)."""
    if row.get("created_by") or row.get("parent") or row.get("app") or row.get("instance_id"):
        return False
    if (row.get("memory_mode") or "persistent") != "persistent":
        return False
    return runs_swarm_mode(row.get("agent"), row.get("agent_kind"), row.get("mode"))


def slot_is_swarm_root(slot: Any) -> bool:
    """Whether live slot *slot* is a Swarm mode root."""
    if slot is None:
        return False
    row = {
        "agent": getattr(slot, "agent", ""),
        "agent_kind": getattr(slot, "agent_kind", ""),
        "mode": getattr(slot, "mode", ""),
        "created_by": getattr(slot, "_created_by", "")
        or getattr(slot, "_saved_created_by", "")
        or "",
        "app": getattr(slot, "_app", "") or "",
        "instance_id": getattr(slot, "instance_id", "") or "",
        "memory_mode": getattr(slot, "memory_mode", "") or "persistent",
    }
    return row_is_swarm_root(row)


#: The prefix of the fenced creator a restore writes for a claim it could not
#: confirm (``session_revive.UNVERIFIED_CREATOR``).
_UNVERIFIED_PREFIX: Final[str] = "unverified:"

#: The slot payload field naming the Swarm mode root a member session belongs to.
MEMBER_ROOT_FIELD: Final[str] = "swarm_root"


def stamp_member_rows(
    rows: list[dict[str, Any]],
    saved_creators: Mapping[str, str] | None = None,
    members: Mapping[str, str] | None = None,
) -> None:
    """Stamp :data:`MEMBER_ROOT_FIELD` on each row a listed Swarm mode root created. IN PLACE.

    That is every swarm member and every worker the chat's orchestrator dispatched.
    The person's list leaves those rows out while the root is in it, the way it
    leaves a Crew Mode root's workers out (``crewModeView``); the Swarm panel's
    Agents tab lists them. A row that already carries a Crew Mode stamp is left
    as it is. *members* (member key -> chat key, the swarm runtime's index of live
    runs) places a member whose creator a restart did not restore. Display only:
    it grants no control.
    """
    roots = {str(r.get("key")) for r in rows if row_is_swarm_root(r)}
    if not roots:
        return
    saved = saved_creators or {}
    for row in rows:
        if row.get("crew_root") or row.get("crew_mode_root"):
            continue
        parent = row.get("parent")
        created_by = str(row.get("created_by") or "")
        if created_by.startswith(_UNVERIFIED_PREFIX):
            # A restored claim the crew log did not back yet: the saved line or the
            # board places the row instead (display only).
            created_by = ""
        creator = (
            (members or {}).get(str(row.get("key")), "")
            or (parent.get("slot") if isinstance(parent, Mapping) else None)
            or created_by
            or saved.get(str(row.get("key")), "")
        )
        if isinstance(creator, str) and creator in roots and creator != row.get("key"):
            row[MEMBER_ROOT_FIELD] = creator


def autostart_posture(state: Any, slot: Any) -> str:
    """``"yolo"`` or ``"trust"`` when the Swarm mode chat *slot* runs under YOLO or
    Trust all, else ``""``.

    Under either, the facilitator's ``swarm_start`` starts the run at once; in the
    normal approval mode the person's Start press does. YOLO is the process-wide
    grant as it reaches this chat (``is_yolo_active`` and ``yolo_reaches``); Trust
    all is the chat's own "trust this session" grant (``slot._trust``), the same two
    a tool approval reads. A scoped grant (``_trust_scope``) does not count.
    """
    if slot is None:
        return ""
    try:
        if state.is_yolo_active() and state.yolo_reaches(slot):
            return "yolo"
    except Exception:
        pass
    return "trust" if getattr(slot, "_trust", False) is True else ""


def swarm_member_keys(root: str, home: Any = None) -> list[str]:
    """The member and checker session keys of every run on *root*'s chat (5.3)."""
    from kiro_crew import swarm_board

    out: list[str] = []
    try:
        for key in swarm_board.board_keys(root, home):
            out += swarm_board.member_sessions(swarm_board.read_events(key, home))
    except swarm_board.SwarmError:
        return out
    return out


def preview_on(cfg: Any = None) -> bool:
    """Whether the ``swarm_mode`` Feature Preview is on (``dashboard.feature_previews``)."""
    try:
        if cfg is None:
            from kiro_crew.config.loader import KiroCrewConfig

            cfg = KiroCrewConfig.load()
        from kiro_crew.edition_locks import feature_previews

        previews = feature_previews(
            getattr(getattr(cfg, "dashboard", None), "feature_previews", None)
        )
        return isinstance(previews, Mapping) and previews.get(PREVIEW_NAME) is True
    except Exception:
        return False


def max_member_cap(cfg: Any = None) -> int:
    """``agent.swarm_max_member_cap``: the largest member cap a brief may set (2..60)."""
    from kiro_crew import swarm_board as sb

    try:
        if cfg is None:
            from kiro_crew.config.loader import KiroCrewConfig

            cfg = KiroCrewConfig.load()
        value = int(cfg.agent.swarm_max_member_cap)
    except Exception:
        value = sb.DEFAULT_MAX_MEMBER_CAP
    return max(sb.MIN_MEMBERS_AT_START, min(value, sb.MAX_MEMBER_CAP))


def member_cap_refusal(member_cap: int, cfg: Any = None) -> str:
    """Why a brief's *member_cap* is over the host's setting, or ``""``."""
    cap = max_member_cap(cfg)
    if member_cap <= cap:
        return ""
    return (
        f"member_cap {member_cap} is over this host's cap of {cap} "
        "(agent.swarm_max_member_cap, at most 60)"
    )


#: Default of ``agent.swarm_member_memory_floor_gb``.
DEFAULT_MEMBER_MEMORY_FLOOR_GB: Final[float] = 3.5


def member_memory_floor_gb(cfg: Any = None) -> float:
    """``agent.swarm_member_memory_floor_gb``: free memory a member needs to open (0 = off)."""
    try:
        if cfg is None:
            from kiro_crew.config.loader import KiroCrewConfig

            cfg = KiroCrewConfig.load()
        value = float(cfg.agent.swarm_member_memory_floor_gb)
    except Exception:
        value = DEFAULT_MEMBER_MEMORY_FLOOR_GB
    return max(0.0, min(value, 1024.0))


def member_memory_hold(cfg: Any = None) -> dict[str, float] | None:
    """``{"free_gb", "floor_gb"}`` when host free memory is below the floor, else ``None``.

    Blocking (reads ``/proc/meminfo`` or the platform reader): call it off the event
    loop. A host whose free memory cannot be read is not held.
    """
    floor = member_memory_floor_gb(cfg)
    if floor <= 0:
        return None
    from kiro_crew.subagent_parts.host_memory import check_memory_available

    try:
        ok, free = check_memory_available(floor)
    except Exception:
        return None
    if ok or free < 0:
        return None
    return {"free_gb": round(free, 2), "floor_gb": floor}
