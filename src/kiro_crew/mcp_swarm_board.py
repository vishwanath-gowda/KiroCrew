"""MCP server ``kirocrew-swarm-board``: the Swarm mode board tools (RFC 5.1).

The facilitator's ``swarm_start`` / ``swarm_status`` / ``swarm_stop`` and a member's
``swarm_read`` / ``swarm_post``. Each is a thin call to the gateway's swarm routes
(``dashboard/handlers/swarm.py``) under the caller's strictly resolved session
identity; the gateway checks the caller against the board, so a facilitator verb
answers only the run's facilitator, a member verb only a session the board names,
and every other caller gets ``not_a_swarm``.

No verb opens, drives or closes a session: the swarm dispatcher, gateway code,
opens every member (5.3). No ``autoApprove`` key on this server; per-tool grants in
each spec's ``allowedTools`` are how the swarm verbs run without a card.
"""

from __future__ import annotations

import json
from typing import Any

from kiro_crew.mcp_core_parts.gateway import _post
from kiro_crew.mcp_core_parts.identity import _resolve_session_key, require_strict_session_key
from kiro_crew.mcp_shared import call_tool_with_logging, run_mcp_stdio_loop
from kiro_crew.mcp_swarm_board_tool_list import (  # noqa: F401 - served as this module's own
    FACILITATOR_TOOLS,
    MEMBER_TOOLS,
    POSTER_TOOLS,
    SERVER,
    SERVER_NAME,
    SERVER_VERSION,
    SWARM_TOOLS,
    _list_tools,
    _redeem_pickup,
)
from kiro_crew.platform import redact_via_context as redact

FACILITATOR_PATH = "/api/swarm/facilitator"
MEMBER_PATH = "/api/swarm/member"
_TIMEOUT_S = 30.0


def _validate_args(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """The gateway validates every field; here only the shape is checked."""
    if not isinstance(args, dict):
        raise ValueError("arguments must be an object")
    return args


def _call_tool_inner(name: str, args: dict[str, Any]) -> str:
    if name not in SWARM_TOOLS:
        return f"Error: unknown tool '{name}'"
    key, err = require_strict_session_key(
        "Error: this session's identity could not be verified strictly, so the swarm "
        "board is not reachable from here.",
        server=SERVER_NAME,
    )
    if not key:
        return err
    body = {"op": name.removeprefix("swarm_"), **args}
    path = MEMBER_PATH if name in MEMBER_TOOLS or name in POSTER_TOOLS else FACILITATOR_PATH
    resp = _post(path, body, session_key=key, timeout=_TIMEOUT_S)
    if resp.get("error"):
        code = resp.get("code") or ""
        return f"Error: {name} was refused" + (f" ({code})" if code else "") + f": {resp['error']}"
    return redact(json.dumps(resp, indent=2, ensure_ascii=False))


def _call_tool(name: str, raw_args: dict[str, Any]) -> str:
    return call_tool_with_logging(
        name,
        raw_args,
        _validate_args,
        _call_tool_inner,
        session_key=_resolve_session_key() or SERVER_NAME,
        downstream_service=SERVER_NAME,
    )


ADVERTISE_CALLER_IDENTITY = SERVER.advertise_caller_identity


def run_mcp_server() -> None:
    """Run the MCP stdio server."""
    _redeem_pickup()
    run_mcp_stdio_loop(
        SERVER.name, SERVER.version, _list_tools, _call_tool, **SERVER.loop_options()
    )
