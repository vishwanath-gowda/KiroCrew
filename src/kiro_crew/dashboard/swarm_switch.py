"""Swarm mode's switch lock (rfc-swarm-mode.md 5.1): ``_swarm_mode_lock_refusal``.

Called first, beside the unchanged ``agent_switch._crew_mode_lock_refusal``, at both
of its seams (before agent resolution and again in the commit window). It returns
``None`` for every chat that is not a Swarm mode root, so other switches are
unchanged.

A Swarm mode chat can be turned off again (switched to another agent) until its
first user message and until a brief is on its board. From then on it stays on the
facilitator, whoever asks; a re-pick of the facilitator itself (a session reset) is
refused too once a board exists, since the board belongs to this chat.
"""

from __future__ import annotations

from typing import Any

from aiohttp import web

from kiro_crew import swarm_board, swarm_mode

SWARM_MODE_LOCKED = "swarm_mode_locked"


def _has_user_message(slot: Any) -> bool:
    return any(
        isinstance(m, dict) and m.get("role") == "user" for m in getattr(slot, "messages", []) or []
    )


def _swarm_mode_lock_refusal(
    slot: Any, agent_name: Any, agent_kind: Any, transcript_has_user: bool = False
) -> web.Response | None:
    """409 ``swarm_mode_locked`` when *slot* is a locked Swarm mode root and this moves it.

    Also refused, for any chat: a switch onto a member spec (only the swarm dispatcher
    opens members), and a switch onto the facilitator of a chat that already has a user
    message (a Swarm mode chat starts empty, as the composer chip offers it). ``None``
    for every other switch, so Conductor mode and plain switches are unchanged.
    """
    if agent_kind in ("", "template") and (
        agent_name in (swarm_mode.SWARM_AGENTS - swarm_mode.SWARM_TEMPLATES)
        or swarm_mode.is_member_agent(agent_name)
        or agent_name == swarm_mode.SWARM_WORKER_AGENT
    ):
        return _refused("Swarm mode's member agents are opened only by the swarm itself")
    if (
        agent_kind in ("", "template")
        and agent_name in swarm_mode.SWARM_TEMPLATES
        and not swarm_mode.slot_is_swarm_root(slot)
        and (transcript_has_user or _has_user_message(slot))
    ):
        return _refused("Swarm mode starts on a new chat, before its first message")
    if not swarm_mode.slot_is_swarm_root(slot):
        return None
    has_board = swarm_board.board_exists(getattr(slot, "key", ""))
    same = agent_name == getattr(slot, "agent", None) and agent_kind in (
        "template",
        getattr(slot, "agent_kind", ""),
    )
    if same and not has_board:
        return None
    if not has_board and not transcript_has_user and not _has_user_message(slot):
        return None
    return _refused("this chat is in Swarm mode, which stays on its facilitator")


def _refused(message: str) -> web.Response:
    return web.json_response({"error": message, "code": SWARM_MODE_LOCKED}, status=409)


async def swarm_root_fork_template(slot: Any, execution: Any) -> str:
    """The template a person's fork of a Swarm mode root runs instead: the default chat.

    ``""`` for every slot that is not a Swarm mode root, so other forks keep the
    parent's agent exactly as before (5.1, "Fork drops the mode").
    """
    import asyncio

    if not swarm_mode.slot_is_swarm_root(slot) or getattr(execution, "member_id", None) is not None:
        return ""
    from kiro_crew.dashboard.chat_fork_conductor import _default_chat_template

    template = await asyncio.to_thread(_default_chat_template)
    return "" if template in swarm_mode.SWARM_AGENTS else template
