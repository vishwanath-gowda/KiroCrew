"""Swarm mode's contract: classification, specs, Conductor mode unchanged (rfc 5.1, 5.10, 5.12)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import crew_mode, swarm_mode


def test_a_swarm_chat_is_not_a_conductor_mode_root() -> None:
    assert not crew_mode.runs_crew_mode("kirocrew-swarm", "template")
    assert "kirocrew-swarm" not in crew_mode.CONDUCTOR_TEMPLATES
    assert "kirocrew-swarm" not in crew_mode.conductor_agents()
    assert crew_mode.stamp_for_switch("kirocrew-swarm", "template") == ""
    assert not crew_mode._row_is_root({"agent": "kirocrew-swarm", "agent_kind": "template"})
    assert swarm_mode.runs_swarm_mode("kirocrew-swarm", "template")
    assert swarm_mode.swarm_mode_stamp("kirocrew-swarm", "template") == "kirocrew-swarm"
    assert not swarm_mode.runs_swarm_mode("kirocrew-swarm", "member")
    assert swarm_mode.row_is_swarm_root({"agent": "kirocrew-swarm", "agent_kind": "template"})
    assert not swarm_mode.row_is_swarm_root({"agent": "kirocrew-swarm", "created_by": "x"})


def test_conductor_templates_are_unchanged() -> None:
    assert crew_mode.CONDUCTOR_TEMPLATES == frozenset(
        {
            "kirocrew-conductor",
            "kirocrew-pipeline-conductor",
            "kirocrew-ledger-conductor",
            "kirocrew-security-conductor",
            "kirocrew-team-lead",
        }
    )


def test_conductor_own_child_agents_and_worker_grants_unchanged() -> None:
    from kiro_crew.agent_parts.spec_grants import _WORKER_WORK_GRANTS
    from kiro_crew.dashboard.chat_turn import tool_approval

    assert "kirocrew-swarm" not in tool_approval._CONDUCTOR_OWN_CHILD_AGENTS
    assert not any("swarm" in g for g in _WORKER_WORK_GRANTS)


def test_kirocrew_work_and_work_dispatch_gain_nothing() -> None:
    from kiro_crew import mcp_work_tool_list
    from kiro_crew.mcp_dashboard_tool_list import (
        _tool_definitions as dash_tools,  # type: ignore[attr-defined]
    )

    names = {t["name"] for t in mcp_work_tool_list._list_tools()}
    assert not any(n.startswith("swarm_") for n in names)
    dispatch = next(t for t in dash_tools() if t["name"] == "work_dispatch")
    props = dispatch["inputSchema"]["properties"]
    assert "include_memory" not in props and "include_lessons" not in props


def test_swarm_server_is_opt_in_and_on_the_include_list() -> None:
    from kiro_crew import agent, mcp_cleanup
    from kiro_crew.dashboard.handlers.sessions_parts.tool_policy import INCLUDE_LIST_SERVERS

    assert "kirocrew-swarm-board" in mcp_cleanup.OPT_IN_BIN_MCP_SERVERS
    assert agent._MANAGED_MCP_SERVERS["kirocrew-swarm-board"]["opt_in"] is True
    assert "kirocrew-swarm-board" in INCLUDE_LIST_SERVERS


def _tools(cfg: dict[str, Any]) -> set[str]:
    return set(cfg["tools"])


def test_facilitator_spec_is_the_exact_allowlist() -> None:
    from kiro_crew.agent_materialization import swarm_agents

    cfg = swarm_agents.facilitator_config()
    assert _tools(cfg) == {
        "fs_read",
        "web_fetch",
        "@kirocrew-core/skill_search",
        "@kirocrew-core/skill_fetch",
        "@kirocrew-core/autonudge_stop",
        # The quiet end of a wake that asks for no message (e2e v11, Opus N38).
        "@kirocrew-core/nothing_to_do",
        "@kirocrew-swarm-board/swarm_start",
        "@kirocrew-swarm-board/swarm_status",
        "@kirocrew-swarm-board/swarm_stop",
        "@kirocrew-swarm-board/swarm_request",
        # The worker half: Conductor mode's ledger and dispatch verbs, named one by one.
        "@kirocrew-work/work_ledger_read",
        "@kirocrew-work/work_ledger_record",
        "@kirocrew-work/work_ask_record",
        "@kirocrew-work/accept_eval",
        "@kirocrew-dashboard/work_dispatch",
        "@kirocrew-dashboard/session_read_message",
        "@kirocrew-dashboard/session_status",
        "@kirocrew-dashboard/worker_capabilities",
        "@kirocrew-dashboard/session_send",
        "@kirocrew-dashboard/session_close",
        # Wakes into its own chat (the gateway refuses every other cron use).
        "@kirocrew-cron/cron_add",
        "@kirocrew-cron/cron_list",
        "@kirocrew-cron/cron_remove",
    }
    for asks in (
        "@kirocrew-swarm-board/swarm_stop",
        "@kirocrew-dashboard/session_send",
        "@kirocrew-dashboard/session_close",
    ):
        assert asks not in cfg["allowedTools"]
    assert cfg["managedToolPolicy"]["honourToolRefs"] is True
    assert set(cfg["mcpServers"]) == {
        "kirocrew-core",
        "kirocrew-cron",
        "kirocrew-swarm-board",
        "kirocrew-dashboard",
        "kirocrew-work",
    }
    for banned in (
        "execute_bash",
        "fs_write",
        "session",
        "@kirocrew-core",
        "@kirocrew-dashboard",
        "@kirocrew-work",
        "@kirocrew-dashboard/session_create",
    ):
        assert banned not in cfg["tools"]


def test_facilitator_mounts_the_conductor_servers_as_they_are() -> None:
    from kiro_crew.agent_materialization import conductor_agents, swarm_agents

    cfg = swarm_agents.facilitator_config()
    same = conductor_agents._conductor_mcp_servers({"mcpServers": {}})
    for name in ("kirocrew-dashboard", "kirocrew-work"):
        assert cfg["mcpServers"][name] == same[name]


def test_the_facilitator_is_not_a_conductor_and_gets_no_bypass() -> None:
    from kiro_crew.dashboard.chat_turn import tool_approval

    assert "kirocrew-swarm" not in crew_mode.CONDUCTOR_TEMPLATES
    assert "kirocrew-swarm" not in crew_mode.conductor_agents()
    assert "kirocrew-swarm" not in tool_approval._CONDUCTOR_OWN_CHILD_AGENTS


def test_member_specs_are_the_exact_allowlists() -> None:
    from kiro_crew.agent_materialization import swarm_agents

    read = swarm_agents.member_config(False)
    assert _tools(read) == {
        "fs_read",
        "grep",
        "glob",
        "web_fetch",
        "web_search",
        "@kirocrew-swarm-board/swarm_read",
        "@kirocrew-swarm-board/swarm_post",
        # Scoped to the member's own folder and the run's shared folder only.
        "fs_write",
    }
    assert set(read["allowedTools"]) == _tools(read) - {"fs_write"}
    assert read["toolsSettings"] == {
        "fs_write": {
            "allowedPaths": [".", "../../shared"],
            "deniedPaths": ["../../board", "../../board/**"],
            "fallbackAction": "deny",
        }
    }
    assert set(read["mcpServers"]) == {"kirocrew-swarm-board"}
    opened = swarm_agents.member_config(True)
    assert {"fs_write", "execute_bash", "tool_search"} <= _tools(opened)
    assert opened["toolsSettings"] == {
        "fs_write": {
            "allowedPaths": [".", "../../shared"],
            "deniedPaths": ["../../board", "../../board/**"],
        }
    }
    assert "execute_bash" not in opened["allowedTools"] and "fs_write" not in opened["allowedTools"]
    assert not any(
        k.startswith("kirocrew-") and k != "kirocrew-swarm-board" for k in opened["mcpServers"]
    )
    for spec in (read, opened):
        assert not any(t.startswith("@kirocrew-core") or t == "session" for t in spec["tools"])
        assert spec["managedToolPolicy"]["honourToolRefs"] is True


def test_swarm_specs_are_owned_not_custom() -> None:
    from kiro_crew import agent_files
    from kiro_crew.acp import default_crew_servers

    for name in ("kirocrew-swarm", "kirocrew-swarm-member-read", "kirocrew-swarm-member-open"):
        assert f"{name}.json" in agent_files.OWNED_KIRO_AGENT_FILES
        assert not default_crew_servers.is_custom_agent(name, {"name": name})


def test_swarm_install_failure_leaves_conductor_held_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failing swarm installer is logged in its own try and never folded into
    ``conductor_held`` (5.12): the source keeps it outside that expression."""
    import inspect

    from kiro_crew.agent_parts import spec_siblings

    src = inspect.getsource(spec_siblings)
    block = src[
        src.index("swarm_agents.install_swarm_agents()")
        - 400 : src.index("swarm_agents.install_swarm_agents()")
        + 400
    ]
    assert (
        "conductor_held"
        not in block.split("swarm_agents.install_swarm_agents()")[1].split(
            "conductor_held = False"
        )[0]
    )
    held_expr = src[
        src.index("conductor_held = (") : src.index(")", src.index("conductor_held = ("))
    ]
    assert "swarm" not in held_expr


def test_swarm_lock_refusal_is_none_for_other_chats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import swarm_board
    from kiro_crew.dashboard import swarm_switch

    monkeypatch.setattr(swarm_board, "swarms_root", lambda home=None: tmp_path)

    class _S:
        key = "k"
        agent = "kirocrew"
        agent_kind = "template"
        mode = ""
        messages = [{"role": "user"}]

    assert swarm_switch._swarm_mode_lock_refusal(_S(), "kirocrew-conductor", "template") is None
    swarm_slot = _S()
    swarm_slot.agent = "kirocrew-swarm"
    swarm_slot.messages = []
    # Before the first message and with no board: may turn off again.
    assert swarm_switch._swarm_mode_lock_refusal(swarm_slot, "kirocrew", "template") is None
    # A first message lands during resolution (the transcript reads a user row).
    refused = swarm_switch._swarm_mode_lock_refusal(swarm_slot, "kirocrew", "template", True)
    assert refused is not None and json.loads(refused.body)["code"] == "swarm_mode_locked"


def test_swarm_inject_kind_is_added_and_others_unchanged() -> None:
    from kiro_crew.dashboard.chat_utils_injected_rows import GATEWAY_PROMPT_INJECT_KINDS

    assert GATEWAY_PROMPT_INJECT_KINDS == {
        "workflow_followup": "workflow",
        "heartbeat_prompt": "heartbeat",
        "swarm_prompt": "swarm",
    }


def test_swarm_preview_is_in_the_flag_list() -> None:
    from kiro_crew.config.sections_dashboard import FEATURE_PREVIEW_FLAGS

    assert "swarm_mode" in FEATURE_PREVIEW_FLAGS


def test_brief_naming_a_bot_or_one_member_is_refused() -> None:
    from kiro_crew import swarm_board as sb

    with pytest.raises(sb.SwarmError):
        sb.parse_brief({"objective": "o", "done_when": "d", "bots": ["x"]})
    with pytest.raises(sb.SwarmError):
        sb.parse_brief({"objective": "o", "done_when": "d", "members_at_start": 1})


def test_managed_servers_serve_exactly_the_allowlists() -> None:
    """The policy answer each managed server reads (5.1): the facilitator's
    kirocrew-core serves only the skill verbs, so task_run is refused; a member gets
    no kirocrew-core or kirocrew-cron verb at all, and no facilitator board verb."""
    from kiro_crew.agent_materialization import swarm_agents
    from kiro_crew.dashboard.handlers.sessions_parts.tool_policy import _policy_answer

    def include(cfg: dict[str, Any]) -> dict[str, list[str]]:
        ans = _policy_answer(cfg["managedToolPolicy"], cfg, cfg["name"], None)
        return {k: sorted(v) for k, v in (ans.get("include") or {}).items()}

    fac = include(swarm_agents.facilitator_config())
    assert fac["kirocrew-core"] == [
        "autonudge_stop",
        "nothing_to_do",
        "skill_fetch",
        "skill_search",
    ]
    assert fac["kirocrew-swarm-board"] == [
        "swarm_request",
        "swarm_start",
        "swarm_status",
        "swarm_stop",
    ]
    assert fac["kirocrew-cron"] == ["cron_add", "cron_list", "cron_remove"]
    for opened in (False, True):
        mem = include(swarm_agents.member_config(opened))
        assert mem["kirocrew-swarm-board"] == ["swarm_post", "swarm_read"]
        assert mem["kirocrew-core"] == [] and mem["kirocrew-cron"] == []


def test_n4_no_switch_onto_a_member_spec_or_onto_the_facilitator_mid_chat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import swarm_board
    from kiro_crew.dashboard import swarm_switch

    monkeypatch.setattr(swarm_board, "swarms_root", lambda home=None: tmp_path)

    class _S:
        key = "k"
        agent = "kirocrew"
        agent_kind = "template"
        mode = ""
        messages: list[dict[str, str]] = []

    plain = _S()
    assert swarm_switch._swarm_mode_lock_refusal(plain, "kirocrew-swarm-member-read", "template")
    assert swarm_switch._swarm_mode_lock_refusal(plain, "kirocrew-swarm", "template") is None
    plain.messages = [{"role": "user"}]
    assert swarm_switch._swarm_mode_lock_refusal(plain, "kirocrew-swarm", "template")
    # Every other switch, Conductor mode's included, is left to the existing checks.
    assert swarm_switch._swarm_mode_lock_refusal(plain, "kirocrew-conductor", "template") is None


def test_member_rows_name_their_listed_swarm_root_and_crew_stamps_are_untouched() -> None:
    root = {"key": "r", "agent": "kirocrew-swarm", "agent_kind": "template"}
    member = {"key": "m", "agent": swarm_mode.SWARM_MEMBER_READ_AGENT, "created_by": "r"}
    saved = {"key": "s", "agent": swarm_mode.SWARM_MEMBER_OPEN_AGENT}
    orphan = {"key": "o", "agent": swarm_mode.SWARM_MEMBER_READ_AGENT, "created_by": "gone"}
    worker = {"key": "p", "agent": "kirocrew", "created_by": "r"}
    stranger = {"key": "x", "agent": "kirocrew", "created_by": "other"}
    rows = [root, member, saved, orphan, worker, stranger]
    crew_mode.stamp_rows(rows)
    before = [dict(r) for r in rows]
    swarm_mode.stamp_member_rows(rows, {"s": "r"})
    assert member["swarm_root"] == "r" and saved["swarm_root"] == "r"
    # A worker the orchestrator dispatched leaves the list with the members.
    assert worker["swarm_root"] == "r"
    assert "swarm_root" not in orphan and "swarm_root" not in stranger
    assert "swarm_root" not in root
    restored = {"key": "q", "agent": swarm_mode.SWARM_MEMBER_READ_AGENT}
    fenced = {"key": "f", "agent": "kirocrew", "created_by": "unverified:creator"}
    swarm_mode.stamp_member_rows([root, restored, fenced], {"f": "r"}, {"q": "r"})
    assert restored["swarm_root"] == "r" and fenced["swarm_root"] == "r"
    for row, old in zip(rows, before):
        assert {k: v for k, v in row.items() if k != "swarm_root"} == old


def test_open_member_gets_the_default_specs_servers_and_edition_servers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The open member mounts the merged default spec's servers whole (its ``mcp.json``
    entries included), drops Kiro Crew's own ``kirocrew-*`` servers, and keeps an
    edition's, ``kirocrew-aim`` and the edition's ``extra_mcp_servers`` alike."""
    import json

    from kiro_crew import agent as agent_mod
    from kiro_crew.agent_materialization import swarm_agents

    entry = {"command": "/bin/true", "args": []}
    (tmp_path / "kirocrew.json").write_text(
        json.dumps(
            {
                "name": "kirocrew",
                "mcpServers": {
                    "slack": entry,
                    "cc_eval": entry,
                    "kirocrew-core": entry,
                    "kirocrew-cron": entry,
                    "kirocrew-aim": entry,
                    "kirocrew-edition-extra": entry,
                },
            }
        )
    )
    monkeypatch.setattr(agent_mod, "kiro_agents_dir_path", lambda: tmp_path)
    monkeypatch.setattr(
        agent_mod, "_extra_mcp_servers", lambda: {"kirocrew-edition-extra": dict(entry)}
    )
    opened = swarm_agents.member_config(True)
    assert set(opened["mcpServers"]) == {
        "kirocrew-swarm-board",
        "slack",
        "cc_eval",
        "kirocrew-aim",
        "kirocrew-edition-extra",
    }
    for name in ("slack", "cc_eval", "kirocrew-aim", "kirocrew-edition-extra"):
        assert f"@{name}" in opened["tools"]
    assert "@kirocrew-core" not in opened["tools"]
    # The read-only member mounts none of them.
    assert set(swarm_agents.member_config(False)["mcpServers"]) == {"kirocrew-swarm-board"}
    # No default spec on disk: the derived config is the fallback.
    (tmp_path / "kirocrew.json").unlink()
    monkeypatch.setattr(
        agent_mod, "build_agent_config", lambda **kw: {"mcpServers": {"github": entry}}
    )
    assert set(swarm_agents.member_config(True)["mcpServers"]) == {
        "kirocrew-swarm-board",
        "github",
    }
