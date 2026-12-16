"""``python -m kiro_crew.channel_host scrub --serve``: the text scrub for a channel server.

A channel server that cannot import ``kiro_crew`` (the Rust build of the Slack
server) asks this command to scrub a bot's tool arguments with
:func:`kiro_crew.security.exfil.redact_exfiltration_urls_then_credentials`, the
scrub the facade and the built-in channel posts use, so a bot that calls the
server without the facade is held to the same text rule.

Each stdin line is ``{"args": {...}}``; each answer is one line (with ``--serve``,
one per request until stdin closes),
``{"ok": true, "args": {...}}`` with every string scrubbed, or ``{"ok": false}``
for a request it cannot read. The server sends nothing it got no ``ok`` for.
"""

from __future__ import annotations

import json
import sys
from typing import Any, BinaryIO

from kiro_crew.channel_host.facade_bridge import _scrub

#: The largest request line read; a longer one is refused, never cut.
_MAX_REQUEST = 1024 * 1024


def answer(line: bytes) -> dict[str, Any]:
    from kiro_crew.security.exfil import redact_exfiltration_urls_then_credentials

    try:
        if len(line) > _MAX_REQUEST:
            raise ValueError("request too large")
        request = json.loads(line)
        args = request.get("args") if isinstance(request, dict) else None
        if not isinstance(args, dict):
            raise ValueError("bad request")
        return {"ok": True, "args": _scrub(args, redact_exfiltration_urls_then_credentials)}
    except Exception:  # fail closed, whatever went wrong
        return {"ok": False}


def serve(stdin: BinaryIO, stdout: BinaryIO, lines: bool = True) -> int:
    """Answer one request per line until stdin closes (*lines*), or just one."""
    while line := stdin.readline(_MAX_REQUEST + 2):
        if len(line) > _MAX_REQUEST and not line.endswith(b"\n"):
            # The rest of an overlong line is read and dropped, so the next answer
            # still matches the next request.
            while (more := stdin.readline(_MAX_REQUEST)) and not more.endswith(b"\n"):
                pass
        stdout.write(json.dumps(answer(line)).encode("utf-8") + b"\n")
        stdout.flush()
        if not lines:
            break
    return 0


def main(serve_lines: bool = False) -> int:
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.platform import boot_platform

    # The scrub reads its exempt hosts from the platform context, as the facade does.
    boot_platform(KiroCrewConfig.load())
    return serve(sys.stdin.buffer, sys.stdout.buffer, serve_lines)
