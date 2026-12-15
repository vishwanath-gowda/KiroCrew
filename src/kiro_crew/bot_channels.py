"""A Bot's channel connections, as the Bots page sets them up.

The one place that turns "connect this Bot to Slack" into a
``channel_servers.servers`` entry (:mod:`kiro_crew.channel_host.settings`) and back.
The channel host stays generic; this catalog is where a chat app the package ships
a server for is named. A new chat app is one more :class:`ChannelType` row.

The entry this writes, for Bot ``Momo`` (slug ``momo``) on Slack::

    "slack-momo": {
      "command": ["<the gateway's python>", "-P", "-m", "kirocrew_channel_slack"],
      "env": {"CHANNEL_REAL": "1",
              "SLACK_BOT_TOKEN": "secret://channel-slack-momo-bot_token",
              "SLACK_APP_TOKEN": "secret://channel-slack-momo-app_token"},
      "account": "momo", "channel_type": "slack", "managed_by": "bots_page",
      "updated_at": 1797300000.0,
      "bots": {"momo": {"bot": "Momo", "allow_senders": ["W0177"]}}
    }

Tokens live in the vault only; the entry holds ``secret://`` references, and a read
never returns a token, only whether one is stored. Pure functions: the route
(``dashboard/handlers/bot_channels.py``) does the I/O.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kiro_crew.channel_host.settings import parse_server, valid_name

#: ``managed_by`` on an entry this module wrote. An entry without it is a hand-written
#: one: it is shown as such and never edited or removed from the Bots page.
MANAGED_BY = "bots_page"
#: The most people a Bot hears, besides being a cap the server applies too.
MAX_SENDERS = 50
_TOKEN_MAX = 500


class ChannelRequestError(ValueError):
    """A request the route refuses with 400; ``code`` is the stable reason."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class SecretField:
    #: The request and response key (``tokens.<id>``, ``has_<id>``).
    id: str
    #: The server's environment name, given a ``secret://`` reference.
    env: str
    #: What a real value starts with, so a pasted wrong token is refused.
    prefix: str


@dataclass(frozen=True)
class ChannelType:
    name: str
    #: The server module, started as ``<python> -P -m <module>``.
    module: str
    secrets: tuple[SecretField, ...]
    #: A chat user id, for each allowed sender. The server reads the Bot's own id
    #: from the chat app (Slack's ``auth.test``), so the page never asks for it.
    user_id: re.Pattern[str]
    #: Set on every entry of this type.
    fixed_env: tuple[tuple[str, str], ...] = ()


CHANNEL_TYPES: dict[str, ChannelType] = {
    "slack": ChannelType(
        name="slack",
        module="kirocrew_channel_slack",
        secrets=(
            SecretField("bot_token", "SLACK_BOT_TOKEN", "xoxb-"),
            SecretField("app_token", "SLACK_APP_TOKEN", "xapp-"),
        ),
        user_id=re.compile(r"^[UWB][A-Z0-9]{2,30}$"),
        fixed_env=(("CHANNEL_REAL", "1"),),
    ),
}


def channel_type(kind: str) -> ChannelType:
    found = CHANNEL_TYPES.get(kind)
    if found is None:
        raise ChannelRequestError("unknown_channel_type", f"unknown channel type {kind!r}")
    return found


def server_name(kind: str, slug: str) -> str:
    """The entry name for Bot *slug* on *kind*: one connection per chat app per Bot."""
    name = f"{kind}-{slug}"
    if not valid_name(name) or not valid_name(slug):
        raise ChannelRequestError("bot_name_too_long", "this Bot's name is too long for a channel")
    return name


def vault_name(server: str, field: SecretField) -> str:
    return f"channel-{server}-{field.id}"


def _secret_ref(server: str, field: SecretField) -> str:
    return f"secret://{vault_name(server, field)}"


def parse_request(kind: str, body: dict[str, Any], *, creating: bool) -> dict[str, Any]:
    """Validate a PUT body into ``{tokens, allow_senders}``.

    A token left out keeps the stored one; creating needs every token. Raises
    :class:`ChannelRequestError` naming the field, never echoing a value.
    """
    ct = channel_type(kind)
    raw_tokens = body.get("tokens", {})
    if not isinstance(raw_tokens, dict):
        raise ChannelRequestError("invalid_tokens", "tokens must be an object")
    tokens: dict[str, str] = {}
    for field in ct.secrets:
        value = raw_tokens.get(field.id, "")
        if not isinstance(value, str):
            raise ChannelRequestError(f"invalid_{field.id}", f"{field.id} must be a string")
        value = value.strip()
        if not value:
            if creating:
                raise ChannelRequestError(f"missing_{field.id}", f"{field.id} is required")
            continue
        if (
            not value.startswith(field.prefix)
            or len(value) > _TOKEN_MAX
            or any(c.isspace() for c in value)
        ):
            raise ChannelRequestError(
                f"invalid_{field.id}", f"{field.id} must start with {field.prefix}"
            )
        tokens[field.id] = value
    unknown = set(raw_tokens) - {f.id for f in ct.secrets}
    if unknown:
        raise ChannelRequestError("invalid_tokens", "tokens has a field this channel does not take")
    senders = body.get("allow_senders")
    if not isinstance(senders, list) or not senders:
        raise ChannelRequestError("missing_allow_senders", "allow_senders needs at least one id")
    clean: list[str] = []
    for sender in senders:
        if not isinstance(sender, str) or not ct.user_id.match(sender.strip()):
            raise ChannelRequestError("invalid_allow_senders", "allow_senders holds a bad id")
        if sender.strip() not in clean:
            clean.append(sender.strip())
    if len(clean) > MAX_SENDERS:
        raise ChannelRequestError(
            "too_many_allow_senders", f"allow_senders holds more than {MAX_SENDERS} ids"
        )
    return {"tokens": tokens, "allow_senders": clean}


def build_entry(
    kind: str,
    slug: str,
    bot: str,
    request: dict[str, Any],
    *,
    now: float,
    python: str = "",
) -> dict[str, Any]:
    """The ``channel_servers.servers`` entry for Bot *bot* (slug *slug*) on *kind*.

    Validated by the host's own parser, so the host never skips what this writes.
    shortcut: the command names the gateway's Python at save time; a moved
    install needs one more save (or a hand edit) until the host resolves it at start.
    """
    ct = channel_type(kind)
    server = server_name(kind, slug)
    env = dict(ct.fixed_env)
    for field in ct.secrets:
        env[field.env] = _secret_ref(server, field)
    # The host starts the server with a clean environment, so a gateway run from a
    # source checkout (its packages on PYTHONPATH, not installed) names where the
    # server package lives. Located without importing it: core never imports it.
    found = importlib.util.find_spec(ct.module)
    if found is not None and found.origin:
        env["PYTHONPATH"] = str(Path(found.origin).parent.parent)
    entry = {
        "command": [python or sys.executable, "-P", "-m", ct.module],
        "env": env,
        "account": slug,
        "channel_type": ct.name,
        "managed_by": MANAGED_BY,
        "updated_at": now,
        "bots": {slug: {"bot": bot, "allow_senders": list(request["allow_senders"])}},
    }
    if parse_server(server, entry) is None:  # pragma: no cover - a catalog bug, never input
        raise ChannelRequestError("invalid_entry", "the channel entry did not validate")
    return entry


def _running_since(state_dir: Path, server: str, bot: str) -> float | None:
    """When the host started *server* for *bot* (its key file's mtime), or ``None``."""
    from kiro_crew.channel_host.host import runtime_file

    # One key file per bot, written once the server listens and removed at stop.
    try:
        return runtime_file(state_dir, server, bot).stat().st_mtime
    except OSError:
        return None


def connections_for(
    servers: dict[str, Any], bot: str, slug: str, state_dir: Path
) -> list[dict[str, Any]]:
    """What the Bots page shows for Bot *bot*: every entry given to it. Blocking.

    Never a token: each secret field reads as ``has_<id>``, true when the entry
    references one. ``restart_needed`` is true until the host has started the entry
    as it is now (no key file for the Bot, or one older than the last save).
    """
    out: list[dict[str, Any]] = []
    for name, raw in sorted(servers.items()):
        if not isinstance(raw, dict):
            continue
        bots = raw.get("bots")
        if not isinstance(bots, dict):
            continue
        for key, b in bots.items():
            if not isinstance(b, dict) or b.get("bot") != bot:
                continue
            kind = str(raw.get("channel_type") or name)
            ct = CHANNEL_TYPES.get(kind)
            raw_env = raw.get("env")
            env: dict[str, Any] = raw_env if isinstance(raw_env, dict) else {}
            managed = raw.get("managed_by") == MANAGED_BY and name == _safe_server(kind, slug)
            since = _running_since(state_dir, name, str(key))
            updated = raw.get("updated_at")
            row: dict[str, Any] = {
                "server": name,
                "channel_type": kind,
                "managed": managed,
                "valid": parse_server(name, raw) is not None,
                "allow_senders": [s for s in b.get("allow_senders", []) if isinstance(s, str)],
                "running": since is not None,
                "restart_needed": since is None
                or (isinstance(updated, (int, float)) and updated > since),
            }
            for field in ct.secrets if ct else ():
                row[f"has_{field.id}"] = str(env.get(field.env, "")).startswith("secret://")
            out.append(row)
    return out


def _safe_server(kind: str, slug: str) -> str:
    try:
        return server_name(kind, slug)
    except ChannelRequestError:
        return ""
