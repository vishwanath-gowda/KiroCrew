"""Swarm board gate 2: Block AWS access (R4), the member sandbox allowlist (D3), named
inputs (D8) and attested board callers (review: Opus M2)."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

import pytest
from governance_chokepoints_helpers import _install, _isolate  # noqa: F401
from test_swarm_member_denies import _EXAMPLES, _mcp, _shell
from test_swarm_routes import ROOT as ROUTES_ROOT
from test_swarm_routes import app  # noqa: F401
from test_swarm_routes import _call, _req

from kiro_crew import swarm_board as sb
from kiro_crew import swarm_mode, swarm_sandbox
from kiro_crew.acp import chat_runtime_sharing, launch
from kiro_crew.agent_materialization import swarm_agents
from kiro_crew.dashboard import swarm_runtime as srt
from kiro_crew.dashboard.handlers import swarm as routes
from kiro_crew.hooks import TOOL_DENY, HookManager
from kiro_crew.platform import governance_profiles as gp
from kiro_crew.platform.interfaces import SpawnIdentity
from kiro_crew.session_allocation_parts import cold_start_reads

# ── R4: AWS open by default, Block AWS access per run ─────────────────────


@pytest.fixture
def profiles(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HookManager:
    _install(None)
    for src in sorted(_EXAMPLES.glob("*.json")):
        (gp._PROFILES_DIR / src.name).write_text(src.read_text(encoding="utf-8"))
    gp.reset_store()
    from kiro_crew import agent as agent_mod

    monkeypatch.setattr(agent_mod, "kiro_agents_dir_path", lambda: tmp_path / "agents")
    monkeypatch.setattr(
        "kiro_crew.config.loader_snapshots.publish_materialized_agents", lambda names: None
    )
    return HookManager()


def test_aws_is_open_by_default_and_the_credentials_file_is_not(profiles: HookManager) -> None:
    agent = swarm_mode.SWARM_MEMBER_OPEN_AGENT
    for command in ("cat ~/.aws/config", "aws s3 ls --profile dev", "AWS_CONFIG_FILE=/c aws s3 ls"):
        assert _shell(profiles, agent, command).action != TOOL_DENY, command
    assert _mcp(profiles, agent, "creds-agent", "get_aws_creds").action != TOOL_DENY
    assert _shell(profiles, agent, "cat ~/.aws/credentials").action == TOOL_DENY
    # Production stays denied whatever the AWS setting.
    assert _shell(profiles, agent, "aws s3 ls --profile Example-Prod-Profile").action == TOOL_DENY


@pytest.mark.parametrize("open_tools", [True, False])
def test_block_aws_denies_creds_agent_and_profile_use(
    profiles: HookManager, open_tools: bool
) -> None:
    name = swarm_agents.install_run_member_spec((), open_tools=open_tools, block_aws=True)
    gp.poll_profiles_fresh()
    assert swarm_mode.is_member_agent(name)
    assert name.startswith(
        swarm_agents.RUN_MEMBER_PREFIX if open_tools else swarm_agents.RUN_MEMBER_READ_PREFIX
    )
    gate = HookManager()
    assert _mcp(gate, name, "creds-agent", "get_aws_creds").action == TOOL_DENY
    for command in ("aws s3 ls --profile dev", "AWS_PROFILE=dev python3 x.py", "cat ~/.aws/config"):
        assert _shell(gate, name, command).action == TOOL_DENY, command
    assert _shell(gate, name, "ls -la").action != TOOL_DENY
    spec = (Path(swarm_agents.agent_mod.kiro_agents_dir_path()) / f"{name}.json").read_text()
    assert "creds-agent" in spec  # named in excludeServers


def test_a_runs_spec_name_covers_every_setting_that_changes_it() -> None:
    names = {
        swarm_agents.run_member_agent(("a",)),
        swarm_agents.run_member_agent(("a",), block_aws=True),
        swarm_agents.run_member_agent((), open_tools=False, block_aws=True),
        swarm_agents.run_member_agent(("a", "b")),
    }
    assert len(names) == 4


def test_the_brief_says_where_aws_stands() -> None:
    open_ = sb.parse_brief({"objective": "o", "done_when": "d"})
    blocked = sb.parse_brief({"objective": "o", "done_when": "d", "block_aws": True})
    assert any(ln.startswith("AWS: open") for ln in open_.text_lines())
    assert any(ln.startswith("AWS: blocked") for ln in blocked.text_lines())
    with pytest.raises(sb.SwarmError):
        sb.parse_brief({"objective": "o", "done_when": "d", "block_aws": "yes"})
    prompt = sb.member_prompt(blocked.as_dict(), "m1")
    assert "AWS access is blocked for this run" in prompt


# ── D3 and D8: the member sandbox ─────────────────────────────────────────


@pytest.fixture
def homes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    home = tmp_path / "home"
    data = home / ".kiro" / "crew"
    kiro = data / "kiro"
    for d in (
        home / ".aws",
        home / ".sbox-session" / "other",
        home / ".signin",
        home / ".aim" / "mcp-servers",
        home / "notes",
        data / "sessions",
        data / "swarms",
        kiro / "sessions" / "0123456789abcdef",
        kiro / "agents",
        kiro / "settings",
    ):
        d.mkdir(parents=True)
    (home / ".aws" / "config").write_text("[profile dev]\n")
    (home / ".aws" / "credentials").write_text("[dev]\nkey=x\n")
    (data / "config.json").write_text("{}")
    runs = data / "workspace" / "swarm-runs" / "chat-1"
    files = runs / "run-2"
    for d in (
        files / "members" / "m1",
        files / "members" / "m2",
        files / "shared",
        runs / "run-1" / "shared",
        runs / "run-1" / "members" / "m1",
        runs / "notes",
        runs / "deliverables",
    ):
        d.mkdir(parents=True)
    monkeypatch.setattr(swarm_sandbox, "_homes", lambda: (str(home), str(data), str(kiro)))
    monkeypatch.setenv("PATH", "/usr/bin")
    return {"home": home, "data": data, "kiro": kiro, "files": files, "runs": runs}


def _place(homes: dict[str, Path], **kw: Any) -> swarm_sandbox.MemberPlace:
    return swarm_sandbox.MemberPlace(files=str(homes["files"]), slot="m1", **kw)


def _under(paths: tuple[str, ...], target: Path) -> bool:
    t = os.path.realpath(target)
    return any(t == p or t.startswith(p + os.sep) for p in paths)


def test_a_member_sees_only_its_folders_the_board_and_runtime(homes: dict[str, Path]) -> None:
    files = homes["files"]
    masks = swarm_sandbox.masks_for(_place(homes), str(files / "members" / "m1"))
    assert masks.hidden_dirs[0] == os.path.realpath(homes["home"])
    opened = (*masks.readonly_dirs, *masks.private_dirs)
    assert _under(masks.private_dirs, files / "members" / "m1")
    assert _under(masks.private_dirs, files / "shared")
    assert _under(masks.readonly_dirs, files / "board")
    assert not _under(masks.private_dirs, files / "board")
    assert _under(masks.readonly_dirs, homes["kiro"] / "agents")
    assert _under(masks.readonly_dirs, homes["home"] / ".aim")
    for hidden in (
        files / "members" / "m2",
        homes["runs"] / "run-1",
        homes["runs"] / "notes",
        homes["data"] / "sessions",
        homes["data"] / "swarms",
        homes["kiro"] / "sessions" / "0123456789abcdef",
        homes["home"] / ".aws",
        homes["home"] / ".sbox-session" / "other",
        homes["home"] / "notes",
    ):
        assert not _under(opened, hidden), hidden
    # Its own kiro-cli session folder is writable, no other.
    assert any("/sessions/" in p for p in masks.private_dirs)
    # R4: ~/.aws/config readable as a file, the credentials file never.
    assert os.path.realpath(homes["home"] / ".aws" / "config") in masks.expose_files
    assert not any(f.endswith("credentials") for f in masks.expose_files)


def test_block_aws_drops_the_aws_config_and_the_sign_in_folders(homes: dict[str, Path]) -> None:
    import json

    (homes["data"] / swarm_sandbox.EXTRA_PATHS_FILE).write_text(
        json.dumps({"aws_signin": [str(homes["home"] / ".signin")]})
    )
    open_ = swarm_sandbox.masks_for(_place(homes))
    assert _under(open_.readonly_dirs, homes["home"] / ".signin")
    masks = swarm_sandbox.masks_for(_place(homes, block_aws=True))
    assert not any(f.endswith(".aws/config") for f in masks.expose_files)
    assert not _under(masks.readonly_dirs, homes["home"] / ".signin")


def test_inputs_open_read_only_and_never_reopen_a_hidden_path(homes: dict[str, Path]) -> None:
    runs, data, home = homes["runs"], homes["data"], homes["home"]
    good = [runs / "run-1" / "shared", runs / "deliverables", home / "notes"]
    (home / "link-to-sessions").symlink_to(data / "sessions")
    bad = [
        data / "sessions",
        home / "link-to-sessions",  # a link is judged by where it leads
        runs / "run-1" / "members" / "m1",
        runs / "notes",
        runs,
        home,
        data,
        home / ".aws",
        homes["files"],  # the current run itself
        home / "missing",
    ]
    for p in good:
        assert swarm_sandbox.input_refusal(str(p), str(homes["files"])) == "", p
    for p in bad:
        assert swarm_sandbox.input_refusal(str(p), str(homes["files"])), p
    masks = swarm_sandbox.masks_for(_place(homes, inputs=tuple(map(str, good + bad))))
    for p in good:
        assert _under(masks.readonly_dirs, p)
    opened = (*masks.readonly_dirs, *masks.private_dirs)
    for p in (data / "sessions", runs / "run-1" / "members" / "m1", runs / "notes"):
        assert not _under(opened, p)


def test_the_host_file_can_add_runtime_paths_but_not_protected_ones(
    homes: dict[str, Path],
) -> None:
    import json

    (homes["home"] / "tools").mkdir()
    (homes["data"] / swarm_sandbox.EXTRA_PATHS_FILE).write_text(
        json.dumps(
            {
                "readonly": [str(homes["home"] / "tools"), str(homes["data"] / "sessions")],
                "writable": [str(homes["home"] / ".sbox-session")],
            }
        )
    )
    masks = swarm_sandbox.masks_for(_place(homes))
    assert _under(masks.readonly_dirs, homes["home"] / "tools")
    opened = (*masks.readonly_dirs, *masks.private_dirs)
    assert not _under(opened, homes["data"] / "sessions")
    assert not _under(opened, homes["home"] / ".sbox-session" / "other")


def test_a_broken_allowlist_hides_everything(
    homes: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(swarm_sandbox, "member_place", lambda key: _place(homes))

    def boom(*a: Any, **k: Any) -> Any:
        raise RuntimeError("allowlist broke")

    monkeypatch.setattr(swarm_sandbox, "_runtime_dirs", boom)
    masks = swarm_sandbox.session_masks("dashboard_m1")
    assert masks == swarm_sandbox.hide_everything()
    assert masks.readonly_dirs == masks.private_dirs == masks.expose_files == ()
    # A member no board or dispatch names: everything hidden too.
    monkeypatch.setattr(
        swarm_sandbox, "member_place", lambda key: swarm_sandbox.MemberPlace(files="", slot="")
    )
    assert swarm_sandbox.session_masks("dashboard_m1") == swarm_sandbox.hide_everything()


class _Slot:
    def __init__(self, agent: str, title: str = "") -> None:
        self.agent = agent
        self.title = title


class _State:
    def __init__(self, slots: dict[str, _Slot]) -> None:
        self.slots = slots

    def get_slot(self, key: str) -> Any:
        return self.slots.get(key)


@pytest.fixture
def runtime(monkeypatch: pytest.MonkeyPatch) -> Any:
    state = _State(
        {
            "dashboard_m1": _Slot(swarm_mode.SWARM_MEMBER_READ_AGENT, "swarm abc m1 attempt 1"),
            "dashboard_worker": _Slot("kirocrew-worker"),
        }
    )
    rt = type("RT", (), {"state": state, "index": {}})()
    monkeypatch.setattr(srt, "_RUNTIME", rt)
    return rt


def test_only_member_sessions_get_swarm_masks(runtime: Any, homes: dict[str, Path]) -> None:
    assert swarm_sandbox.member_place("dashboard_worker") is None
    assert swarm_sandbox.session_masks("dashboard_worker") is None
    assert launch.resolve_swarm_masks(SpawnIdentity("dashboard_worker"), "auto") is None
    # Before the board names it, the dispatch's title finds the member's place.
    swarm_sandbox.expect_member("swarm abc m1 attempt 1", _place(homes))
    try:
        place = swarm_sandbox.member_place("dashboard_m1")
        assert place is not None and place.slot == "m1"
    finally:
        swarm_sandbox.forget_member("swarm abc m1 attempt 1")
    assert swarm_sandbox.member_place("dashboard_m1") == swarm_sandbox.MemberPlace("", "")


def test_a_member_spawn_is_refused_where_masks_cannot_apply(
    runtime: Any, homes: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    import kiro_crew.sandbox as sandbox

    monkeypatch.setattr(sandbox, "credential_mask_applies", lambda mode: False)
    with pytest.raises(launch.SessionMaskRefused):
        launch.resolve_swarm_masks(SpawnIdentity("dashboard_m1"), "off")
    monkeypatch.setattr(sandbox, "credential_mask_applies", lambda mode: True)
    hidden, ro, rw, files = launch.resolve_swarm_masks(SpawnIdentity("dashboard_m1"), "auto")
    assert hidden and ro == rw == files == ()  # no place yet: everything hidden


def test_a_member_never_takes_a_pooled_or_shared_runtime(runtime: Any) -> None:
    assert cold_start_reads._session_masks_need_cold_start("dashboard_m1") is True
    reason = chat_runtime_sharing.chat_sharing_ineligible_reason(
        session_key="dashboard_m1",
        memory_mode="persistent",
        sharing_enabled=True,
        backend="kas",
        member_context=False,
    )
    assert reason == "swarm_member_sandbox"
    other = chat_runtime_sharing.chat_sharing_ineligible_reason(
        session_key="dashboard_worker",
        memory_mode="persistent",
        sharing_enabled=True,
        backend="kas",
        member_context=False,
    )
    assert other != "swarm_member_sandbox"


def test_start_is_refused_where_members_cannot_be_hidden(
    app: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    monkeypatch.setattr(routes, "member_sandbox_refusal", lambda: "no sandbox here")
    from kiro_crew.dashboard import session_control as sc

    async def ready() -> None:
        return None

    monkeypatch.setattr(sc, "prewarm_enabled_check", ready)
    monkeypatch.setattr(sc, "session_control_enabled", lambda: True)
    monkeypatch.setattr(srt, "backend_refusal", lambda state, slot: "")
    out = asyncio.run(routes._start_gates(app["state"], ROUTES_ROOT, "start"))
    assert out is not None and out.status == 409 and b"sandbox_required" in out.body


def test_the_sandbox_check_names_the_tier(monkeypatch: pytest.MonkeyPatch) -> None:
    import kiro_crew.sandbox as sandbox

    monkeypatch.setattr(sandbox, "credential_mask_applies", lambda mode: False)
    assert "cannot hide folders" in routes.member_sandbox_refusal()
    monkeypatch.setattr(sandbox, "credential_mask_applies", lambda mode: True)
    assert routes.member_sandbox_refusal() == ""


def test_swarm_start_refuses_an_input_members_may_not_read(
    app: dict[str, Any], tmp_path: Path  # noqa: F811
) -> None:
    slot = app["state"].slots[ROUTES_ROOT]
    slot.messages = [{"role": "user", "content": "Budget 50.", "meta": {"human": True}}]
    body = {
        "op": "start",
        "objective": "o",
        "done_when": "d",
        "budget_credits": 50,
        "inputs": [str(tmp_path / "nowhere")],
    }
    status, out = _call(routes.api_swarm_facilitator, _req(app["app"], "POST", "/f", body))
    assert status == 409 and out["code"] == "input_refused"


# ── Opus M2: only an attested caller writes the board ─────────────────────


def test_an_unattested_member_call_is_refused(app: dict[str, Any]) -> None:  # noqa: F811
    req = _req(app["app"], "POST", "/api/swarm/member", {"op": "read"})
    req["peer_verified"] = None
    status, body = _call(routes.api_swarm_member, req)
    assert status == 403 and body["code"] == "caller_unattested"
    # A TCP call whose session token verified is attested.
    req = _req(app["app"], "POST", "/api/swarm/member", {"op": "read"})
    req["peer_verified"] = None
    req["unattested_session_key"] = False
    status, body = _call(routes.api_swarm_member, req)
    assert body.get("code") != "caller_unattested"


def test_the_attest_rule_has_an_operator_rollback(
    app: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    monkeypatch.setenv(routes.MEMBER_ATTEST_ENV, "0")
    req = _req(app["app"], "POST", "/api/swarm/member", {"op": "read"})
    req["peer_verified"] = None
    assert routes.member_caller_attested(req)


def test_the_panels_block_aws_edit_reaches_the_run(
    app: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from kiro_crew.dashboard import session_control as sc

    sb.record_brief(ROUTES_ROOT, sb.parse_brief({"objective": "o", "done_when": "d"}))

    async def _noop(*a: Any) -> None:
        return None

    seen: list[bool] = []

    def spec_for(brief: sb.Brief) -> tuple[dict[str, Any], str]:
        seen.append(brief.block_aws)
        return {"servers": [], "member_agent": "kirocrew-swarm-member-read-rdeadbeef"}, ""

    monkeypatch.setattr(sc, "prewarm_enabled_check", _noop)
    monkeypatch.setattr(sc, "session_control_enabled", lambda: True)
    monkeypatch.setattr(srt, "backend_refusal", lambda state, slot: "")
    monkeypatch.setattr(app["rt"], "tick_root", _noop)
    monkeypatch.setattr(routes, "_member_spec_for", spec_for)
    status, body = _call(
        routes.api_chat_swarm_start,
        _req(app["app"], "POST", "/start", {"brief": {"block_aws": True}}),
    )
    assert status == 200, body
    ev = sb.read_events(ROUTES_ROOT)
    assert sb.brief_of(ev)["block_aws"] is True and seen == [True]
    assert any(ln.startswith("AWS: blocked") for ln in body["brief_lines"])
