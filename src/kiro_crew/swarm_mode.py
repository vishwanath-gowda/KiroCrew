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

import re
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
#: The worker spec a Swarm mode orchestrator's ``work_dispatch`` opens: the stock
#: worker under its own name, so a deny profile can bind to swarm workers without
#: touching Conductor mode's ``kirocrew-worker``.
SWARM_WORKER_AGENT: Final[str] = "kirocrew-swarm-worker"
#: The two narrow worker kinds a Swarm mode orchestrator may dispatch by name (e2e v4):
#: a poster with the person's Slack post tool only, and a mail reader with the
#: person's Outlook read tools only. No other caller may open either.
SWARM_POSTER_AGENT: Final[str] = "kirocrew-swarm-poster"
SWARM_MAIL_READER_AGENT: Final[str] = "kirocrew-swarm-mail-reader"
SWARM_SCOPED_WORKERS: Final[frozenset[str]] = frozenset(
    {SWARM_POSTER_AGENT, SWARM_MAIL_READER_AGENT}
)
#: Every worker kind a Swarm mode orchestrator opens: they run on the chat's model
#: unless the dispatch names one (e2e v5, Grok N9).
SIDE_WORKER_AGENTS: Final[frozenset[str]] = frozenset(
    {SWARM_WORKER_AGENT, SWARM_POSTER_AGENT, SWARM_MAIL_READER_AGENT}
)
#: The Slack MCP tools a poster may call (a reply is a post with a thread), and the
#: Outlook MCP tools a mail reader may call. Matched by tool name on a person server
#: whose name contains ``slack`` / ``outlook``.
POSTER_TOOLS: Final[tuple[str, ...]] = ("post_message",)
#: ``email_subject_search`` is served by Kiro Crew's metadata-only relay in front of the
#: person's Outlook server (``kiro_crew.swarm_mail_proxy``, e2e v7 GPT M3).
#: Metadata only: ``email_read`` (full bodies) is never mounted (internal b62cbe3).
MAIL_READ_TOOLS: Final[tuple[str, ...]] = (
    "email_inbox",
    "email_search",
    "email_subject_search",
)
#: Values only the shipped example deny profiles hold; a profile still holding one
#: is not the operator's own, and a run does not start on it.
DENY_PLACEHOLDERS: Final[tuple[str, ...]] = (
    "Example-Prod-Profile",
    "111122223333",
    "example_prod_write_tool",
    "example-cred refresh",
)
MEMBER_AGENTS: Final[frozenset[str]] = frozenset(
    {
        SWARM_MEMBER_READ_AGENT_FILENAME.removesuffix(".json"),
        SWARM_MEMBER_OPEN_AGENT_FILENAME.removesuffix(".json"),
    }
)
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


#: The cron tools a Swarm mode root (the orchestrator) is granted, and the
#: ``cron_add`` arguments it may set: a wake into its own chat, nothing else.
ORCHESTRATOR_CRON_TOOLS: Final[tuple[str, ...]] = ("cron_add", "cron_list", "cron_remove")
_WAKE_ADD_FIELDS: Final[frozenset[str]] = frozenset(
    {
        "name",
        "message",
        "every",
        "cron_expr",
        "at",
        "at_time",
        "delay",
        "timezone",
        "skip_dates",
        "strict_schedule",
        "notify_only",
    }
)


def orchestrator_cron_refusal(name: str, arguments: Mapping[str, Any]) -> str:
    """Why a Swarm mode root may not make this cron call, or ``""``.

    A root may add, list and remove its own wakes only. A wake carries a name, a
    message and a schedule, and lands in the root's own chat as a turn: no script,
    command, other agent, Bot, channel, approval mode or tab of its own, so a
    cron cannot give the orchestrator a shell, a write or another session's tools.
    """
    if name not in ORCHESTRATOR_CRON_TOOLS:
        return f"a Swarm mode chat may use only {', '.join(ORCHESTRATOR_CRON_TOOLS)}"
    if name == "cron_add":
        extra = sorted(set(arguments) - _WAKE_ADD_FIELDS)
        if extra:
            return (
                "a Swarm mode chat's cron is a wake into its own chat: name, message and a "
                f"schedule only (refused: {', '.join(extra)})"
            )
        if arguments.get("notify_only") is False:
            return "a Swarm mode chat's cron is a wake (notify_only), not an agent job"
    return ""


def swarm_root_of(state: Any, session_key: str) -> Any:
    """The live Swarm mode root slot whose session is *session_key*, or ``None``.

    *session_key* is a caller's or a cron job creator's key: a slot key or the
    history key a slot writes (``session_control.caller_slot_key``).
    """
    if not session_key or state is None:
        return None
    from kiro_crew.dashboard.session_control import caller_slot_key

    try:
        slot = state.get_slot(session_key)
        if slot is None:
            slot = state.get_slot(caller_slot_key(state, session_key) or "")
    except Exception:
        # A state with no slot directory (a bare gateway, a test double) has no root.
        return None
    return slot if slot is not None and slot_is_swarm_root(slot) else None


def wake_label(name: str) -> str:
    """A cron job's name as the wake wrapper ``[Cron notification from "<label>"]`` holds it.

    A quote, a bracket or a line break in the name would break the wrapper.
    """
    return re.sub(r'["\]\[\r\n]', " ", name)[:80] or "wake"


async def deliver_wake(state: Any, job: Any, text: str) -> bool:
    """Deliver a wake a Swarm mode root scheduled into that root's own chat as a turn.

    ``True`` when *job* was made by a live Swarm mode root and the message was
    delivered (or queued) there; ``False`` for every other job, which keeps its
    reminder delivery unchanged.
    """
    slot = swarm_root_of(state, str(getattr(job, "session_key", "") or ""))
    if slot is None:
        return False
    from kiro_crew.dashboard import session_deliver
    from kiro_crew.dashboard.state import CRON_NOTIFY_END, CRON_NOTIFY_PREFIX

    label = wake_label(str(getattr(job, "name", "") or "wake"))
    wrapped = f'{CRON_NOTIFY_PREFIX}"{label}"]\n{text}\n{CRON_NOTIFY_END}'
    outcome = await session_deliver.deliver(
        state, slot, wrapped, session_deliver.cron(label), evict_oldest=True
    )
    state.push_slots_update()
    return outcome not in (session_deliver.QUEUE_FULL, session_deliver.NOT_DELIVERED)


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


def preview_state(cfg: Any = None) -> bool | None:
    """The ``swarm_mode`` Feature Preview: ``True`` on, ``False`` off, ``None`` unreadable.

    The runtime rolls every run back only on an explicit off; a config that could
    not be read (mid-write, a validation error) changes nothing.
    """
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
        return None


def preview_on(cfg: Any = None) -> bool:
    """Whether the ``swarm_mode`` Feature Preview is on (``dashboard.feature_previews``)."""
    return preview_state(cfg) is True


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


def poster_dry_run(cfg: Any = None) -> bool:
    """``agent.swarm_poster_dry_run``: posters write posts.md instead of sending.
    Unreadable config answers ``True`` (send nothing)."""
    try:
        if cfg is None:
            from kiro_crew.config.loader import KiroCrewConfig

            cfg = KiroCrewConfig.load()
        return bool(cfg.agent.swarm_poster_dry_run)
    except Exception:
        return True


def scoped_worker_refusal(state: Any, caller_key: str, agent: str) -> str:
    """Why *caller_key* may not open *agent*, ``""`` when it may: a poster or mail
    reader opens only from a Swarm mode orchestrator."""
    if agent.strip() in SWARM_SCOPED_WORKERS and swarm_chat_of_caller(state, caller_key) is None:
        return f"{agent.strip()} is opened only by a Swarm mode orchestrator"
    if agent.strip() == SWARM_MAIL_READER_AGENT:
        from kiro_crew.agent_materialization.swarm_agents import mail_reader_unavailable

        try:
            why = mail_reader_unavailable()
        except Exception:  # noqa: BLE001 - an unreadable spec opens nothing it cannot use
            why = "the person's MCP servers could not be read"
        if why:
            return f"the mail reader was not opened: {why}"
        try:
            from kiro_crew.agent_materialization.swarm_agents import refresh_mail_reader_spec

            refresh_mail_reader_spec()
        except Exception:  # noqa: BLE001 - the spec written at boot still opens
            import logging

            logging.getLogger(__name__).debug("mail reader spec not refreshed", exc_info=True)
    return ""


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


#: Default of ``agent.swarm_member_cost_gb``.
DEFAULT_MEMBER_COST_GB: Final[float] = 2.5


def member_cost_gb(cfg: Any = None) -> float:
    """``agent.swarm_member_cost_gb``: what one member is first assumed to cost, servers included."""
    try:
        if cfg is None:
            from kiro_crew.config.loader import KiroCrewConfig

            cfg = KiroCrewConfig.load()
        value = float(cfg.agent.swarm_member_cost_gb)
    except Exception:
        value = DEFAULT_MEMBER_COST_GB
    return max(0.0, min(value, 64.0))


def host_free_gb() -> float:
    """Host free memory in GB, ``-1.0`` when it cannot be read. Blocking."""
    from kiro_crew.subagent_parts.host_memory import check_memory_available

    try:
        return float(check_memory_available(0.0)[1])
    except Exception:
        return -1.0


def member_memory_hold(cfg: Any = None, extra_gb: float = 0.0) -> dict[str, float] | None:
    """``{"free_gb", "floor_gb", "cost_gb"}`` when host free memory less *extra_gb* (one
    member's cost) is below the floor, else ``None``.

    Blocking (reads ``/proc/meminfo`` or the platform reader): call it off the event
    loop. A host whose free memory cannot be read is not held.
    """
    floor = member_memory_floor_gb(cfg)
    if floor <= 0:
        return None
    from kiro_crew.subagent_parts.host_memory import check_memory_available

    try:
        ok, free = check_memory_available(floor + max(0.0, extra_gb))
    except Exception:
        return None
    if ok or free < 0:
        return None
    return {"free_gb": round(free, 2), "floor_gb": floor, "cost_gb": round(extra_gb, 2)}


def swarm_chat_of_caller(state: Any, caller_key: str) -> Any:
    """The Swarm mode root slot a session create's caller belongs to: the orchestrator
    itself, or a member of one of its runs; ``None`` for every other caller."""
    root = swarm_root_of(state, caller_key)
    if root is not None or state is None or not caller_key:
        return root
    try:
        slot = state.get_slot(caller_key)
    except Exception:
        return None
    if slot is None or not is_member_agent(getattr(slot, "agent", "")):
        return None
    try:
        from kiro_crew.dashboard import swarm_runtime

        rt = swarm_runtime._RUNTIME
        board = rt.root_of_member(str(getattr(slot, "key", caller_key))) if rt else ""
    except Exception:
        return None
    if not board:
        return None
    from kiro_crew import swarm_board

    return swarm_root_of(state, swarm_board.chat_of(board))


def worker_agent_for(state: Any, caller_key: str, agent: str, agent_kind: str) -> tuple[str, str]:
    """``(agent, agent_kind)`` a session create opens.

    From a Swarm mode chat (its orchestrator or a member) every agent but the poster
    and the mail reader opens as the swarm worker spec, the default agent and an
    omitted agent included (e2e v6, Grok N10: ``agent: kirocrew`` opened the default
    agent with the whole Outlook server). Every other caller, Conductor mode's
    included, is returned as given.
    """
    if swarm_chat_of_caller(state, caller_key) is None:
        return agent, agent_kind
    if agent.strip() in SWARM_SCOPED_WORKERS:
        return agent.strip(), agent_kind or "template"
    return SWARM_WORKER_AGENT, "template"


#: The name prefix of a run's own open member spec (a brief with a server allowlist).
RUN_MEMBER_PREFIX: Final[str] = "kirocrew-swarm-member-open-r"
RUN_MEMBER_READ_PREFIX: Final[str] = "kirocrew-swarm-member-read-r"


def is_member_agent(name: object) -> bool:
    """Whether *name* is a swarm member spec: the two stock ones or a run's own."""
    return isinstance(name, str) and (
        name in MEMBER_AGENTS or name.startswith((RUN_MEMBER_PREFIX, RUN_MEMBER_READ_PREFIX))
    )


def member_keys_of_root(state: Any, root: str) -> list[str]:
    """Live member sessions *root* created on a member spec (for a corrupt board's cleanup)."""
    out: list[str] = []
    try:
        slots = list(getattr(state, "_slots", {}).values())
    except Exception:
        return out
    for slot in slots:
        creator = str(getattr(slot, "_created_by", "") or "")
        if creator == root and is_member_agent(getattr(slot, "agent", "")):
            out.append(str(getattr(slot, "key", "")))
    return [k for k in out if k]


#: ``{chat: (computed at, credits)}``: the chat's spend today, as last read. Kept
#: here (a leaf) so the runtime can drop it on every settle without importing the
#: handlers.
_DAILY: dict[str, tuple[float, float]] = {}


def daily_cached(chat: str) -> tuple[float, float] | None:
    return _DAILY.get(chat)


def daily_store(chat: str, at: float, credits: float) -> None:
    _DAILY[chat] = (at, credits)


def invalidate_daily(key: str) -> None:
    """Drop the cached spend-today figure of *key*'s chat (a settle, start or dispatch)."""
    from kiro_crew import swarm_board

    _DAILY.pop(swarm_board.chat_of(key), None)
    _DAILY.pop("*gateway*", None)  # the gateway-wide figure (handlers.swarm.GATEWAY_DAILY_KEY)
