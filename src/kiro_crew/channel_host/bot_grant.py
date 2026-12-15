"""A channel server entry given to one Bot: its own chat hears and answers.

A bot entry may name a Bot record (``channel_servers.servers.<server>.bots.<name>.bot``)
instead of a session key. The Bots page writes such entries
(:mod:`kiro_crew.channel_host.bot_channels`); an agent cannot, since ``config.json``
is read-only in its sandbox. The gateway then does two things for that Bot, and the
channel server does neither:

* inbound: :func:`resolve_grants` points the bot's events at the Bot's own chat
  (its pinned thread, the one the Bots page opens). Delivery stays in the gateway
  (``deliver.deliver_to_session``), so the channel server never names a session or
  a workspace and never reads one;
* outbound: :func:`granted_servers` adds the entry's stdio facade to that Bot
  chat's MCP servers (``bot_chat_app_tools.conductor_session_spec``), so the Bot
  replies with the server's own tools.

Session control's caller, workspace and create checks are not touched. A grant
reaches exactly the one Bot it names.

shortcut: one chat per Bot for every conversation of the entry, resolved when the
host starts; upgrade to one gateway-opened session per conversation and a live
re-read of grants when the host can start and stop without a restart.
"""

from __future__ import annotations

import dataclasses
import logging
import sys
from typing import Any

from kiro_crew.channel_host.settings import ServerSpec

logger = logging.getLogger(__name__)


def _bot_chat_session(cfg: Any, crew_bot: str) -> str | None:
    """``dashboard:<slot>`` of *crew_bot*'s own chat, or ``None`` when it is no Bot. Blocking."""
    from kiro_crew import members as members_mod
    from kiro_crew.dashboard.handlers.members_thread import _member_thread_slot

    if crew_bot not in cfg.agents:
        return None
    slug = members_mod.member_slug(crew_bot, cfg)
    binding = members_mod.read_dm_binding(slug)
    if binding is not None and binding.get("member") == crew_bot:
        return f"dashboard:{binding['slot_key']}"
    slot_key, _generation = _member_thread_slot(cfg, crew_bot, slug)
    return f"dashboard:{slot_key}"


def resolve_grants(specs: list[ServerSpec], cfg: Any) -> list[ServerSpec]:
    """*specs* with each Bot grant's session set to that Bot's own chat. Blocking.

    A grant naming no Bot is dropped with a warning; entries with a session key
    are kept as they are.
    """
    out = []
    for spec in specs:
        bots = []
        for b in spec.bots:
            if not b.crew_bot:
                bots.append(b)
                continue
            try:
                session = _bot_chat_session(cfg, b.crew_bot)
            except Exception:  # noqa: BLE001 - one bad grant must not stop the others
                logger.warning(
                    "channel host: grant %s/%s unreadable", spec.name, b.name, exc_info=True
                )
                session = None
            if session is None:
                logger.warning(
                    "channel host: %s/%s names no Bot %r; skipped", spec.name, b.name, b.crew_bot
                )
                continue
            logger.info("channel host: %s/%s delivers to Bot %r", spec.name, b.name, b.crew_bot)
            bots.append(dataclasses.replace(b, session=session))
        out.append(dataclasses.replace(spec, bots=tuple(bots)))
    return out


def facade_entry(server: str, bot: str, home: str) -> dict[str, Any]:
    """The stdio MCP entry that gives a Bot chat *server*'s tools as *bot*."""
    return {
        "command": sys.executable,
        # The facade reads this gateway's key file, never another home's.
        "env": {"KIROCREW_HOME": home},
        "args": ["-P", "-m", "kiro_crew.channel_host", "connect", "--server", server, "--bot", bot],
    }


def granted_servers(slug: str, cfg: Any = None) -> dict[str, dict[str, Any]]:
    """``{alias: facade entry}`` for every grant to Bot *slug*. Blocking. Never raises.

    Empty while the ``channel_servers`` preview is off. The alias is the entry's
    ``channel_type`` (so the Bot's tools read ``slack/...``), or the server name
    when two grants share a type.
    """
    try:
        from kiro_crew.channel_host.boot import PREVIEW_NAME
        from kiro_crew.edition_locks import preview_on

        if cfg is None:
            from kiro_crew.config.loader import KiroCrewConfig

            cfg = KiroCrewConfig.load()
        section = getattr(cfg, "channel_servers", None)
        if not slug or section is None or not preview_on(PREVIEW_NAME, cfg):
            return {}
        from kiro_crew import members as members_mod
        from kiro_crew.channel_host.settings import parse_servers
        from kiro_crew.config.paths import data_home

        home = str(data_home())
        out: dict[str, dict[str, Any]] = {}
        for spec in parse_servers(section.servers):
            for b in spec.bots:
                if not b.crew_bot or b.crew_bot not in cfg.agents:
                    continue
                if members_mod.member_slug(b.crew_bot, cfg) != slug:
                    continue
                alias = spec.policy_member if spec.policy_member not in out else spec.name
                out[alias] = facade_entry(spec.name, b.name, home)
        return out
    except Exception:  # noqa: BLE001 - an unreadable grant mounts nothing
        logger.warning("channel host: grants for %s unreadable", slug, exc_info=True)
        return {}
