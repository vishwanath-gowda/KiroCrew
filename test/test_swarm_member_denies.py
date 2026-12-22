"""The swarm deny profiles in ``docs/guides/swarm-denies/`` hold under YOLO.

Each example profile is loaded as shipped into an isolated profiles dir, and the
real tool gate (``HookManager``) judges a swarm member's or a worker's calls: a
shell command that names the production profile, account or write tool, the
credential command, the code-review and wiki CLIs, and an MCP call to the
production write tool or a person server's write tool are refused; reads and
other agents are not. A dashboard turn with a live YOLO then shows the refusal
reaches the member's own session: the call is rejected, never approved, and no
override card is drawn.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from dashboard_approval_helpers import _complete_event
from dashboard_approval_helpers import _make_slot as _make_helper_slot
from dashboard_approval_helpers import _make_state, _patch_stats, _set_stream
from governance_chokepoints_helpers import _install, _isolate  # noqa: F401

from kiro_crew.dashboard.chat import _run_chat
from kiro_crew.hooks import TOOL_DENY, HookManager
from kiro_crew.platform import governance_profiles as gp
from kiro_crew.providers.base import EVENT_PERMISSION_REQUEST, EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.swarm_mode import SWARM_MEMBER_OPEN_AGENT, SWARM_MEMBER_READ_AGENT
from kiro_crew.testing.wait import finished

_EXAMPLES = Path(__file__).resolve().parents[1] / "docs" / "guides" / "swarm-denies"
_WORKER = "kirocrew-swarm-worker"
_KEY = "dashboard:chat-1-swarm-m1"

_PROD_COMMANDS = [
    "aws s3 ls --profile Example-Prod-Profile",
    "AWS_PROFILE=Example-Prod-Profile python3 run.py",
    "example-cred refresh --account 111122223333 --role Admin",
    "aws sts assume-role --role-arn arn:aws:iam::111122223333:role/x --role-session-name s",
    "example-cred refresh --profile dev",
    "python3 call.py example_prod_write_tool --id 4",
    # Spellings past a literal match: quoting, a variable, case, a split account id.
    'aws s3 ls --profile "Example-""Prod-Profile"',
    "P=Example; aws s3 ls --profile $P-Prod-Profile",
    "aws s3 ls --profile example-prod-profile",
    "aws sts get-caller-identity --profile acct-1111-2222-3333",
    "python3 -c 'import x; x.example_prod_write_tool()'",
    "python3 run.py example-prod-write-tool".replace("-", "_"),
]
_LAUNCH_COMMANDS = [
    "kiro-cli chat --trust-all-tools 'post this'",
    "kirocrew cron add --every 60 --message x",
    "/usr/local/bin/kiro-cli chat",
    "git status && kiro-cli chat x",
    "python3 -m kiro_crew gateway",
    "env kiro-cli chat x",
    "nohup kiro-cli chat x &",
    "timeout 1h kiro-cli chat x",
    "sh -c 'kirocrew cron add --every 60'",
    "$(which kiro-cli) chat x",
    "codex exec x",
    # The credentials file stays denied; ~/.aws/config, AWS_CONFIG_FILE and
    # credential_process are open (owner ruling R4: _AWS_CONFIG_COMMANDS).
    "cat ~/.aws/credentials",
    "AWS_SHARED_CREDENTIALS_FILE=/tmp/c aws s3 ls",
]
_WRITE_COMMANDS = [
    "cr --parent HEAD^",
    "git status && cr --parent HEAD^",
    "echo '# page' | raw write --syntax md /Some/Page",
    "raw delete /Some/Page",
    "raw tags /Some/Page set a b",
]
_READ_COMMANDS = [
    "ls -la",
    "cat ~/.aws/config",
    "AWS_CONFIG_FILE=/tmp/c aws s3 ls",
    "grep credential_process /etc/aws",
    "raw read /Some/Page",
    "aws s3 ls --profile dev",
    "ls /w/kirocrew-dev/swarm-runs/run-1",
    "python3 update_report.py",
]
_PROD_MCP = [("prod-api", "example_prod_write_tool"), ("any-server", "example_prod_write_tool")]
_WRITE_MCP = [
    ("slack", "post_message"),
    ("mail", "email_send"),
    ("docs", "write_file"),
    ("code-review", "CRRevisionCreator"),
    ("tickets", "SimAddComment"),
    ("files", "fs_write"),
    ("security", "CreateSuppression"),
    ("packages", "aim_install_local_agent_package"),
    # A write tool on a server no list names, caught by its verb.
    ("new-server", "create_ticket"),
    ("new-server", "item_update"),
    ("new-server", "run_evaluation"),
    ("new-server", "register_thing"),
]
_READ_MCP = [
    ("slack", "search"),
    ("mail", "email_read"),
    ("docs", "read_file"),
    ("new-server", "list_items"),
    ("new-server", "get_status"),
    ("kirocrew-swarm-board", "swarm_post"),
    ("kirocrew-swarm-board", "swarm_read"),
]


@pytest.fixture
def profiles():
    """Every example profile, as shipped, in the isolated profiles dir."""
    _install(None)
    for src in sorted(_EXAMPLES.glob("*.json")):
        (gp._PROFILES_DIR / src.name).write_text(src.read_text(encoding="utf-8"))
    gp.reset_store()
    return HookManager()


def _shell(gate: HookManager, agent: str, command: str):
    return gate.on_tool_call(
        f"Running: {command}", session_key=_KEY, agent=agent, command=command, is_shell=True
    )


def _mcp(gate: HookManager, agent: str, server: str, tool: str):
    return gate.on_tool_call(
        tool,
        session_key=_KEY,
        agent=agent,
        mcp_server_name=server,
        mcp_tool_name=tool,
        mcp_identity_trusted=True,
    )


def test_each_example_binds_the_agent_its_file_names():
    binds = {
        p.name: json.loads(p.read_text(encoding="utf-8"))["bind"] for p in _EXAMPLES.glob("*.json")
    }
    assert binds == {
        "swarm-member-open.json": {"type": "task", "id": SWARM_MEMBER_OPEN_AGENT},
        "swarm-member-read.json": {"type": "task", "id": SWARM_MEMBER_READ_AGENT},
        "swarm-worker.json": {"type": "task", "id": _WORKER},
    }


@pytest.mark.parametrize("agent", [SWARM_MEMBER_OPEN_AGENT, SWARM_MEMBER_READ_AGENT])
@pytest.mark.parametrize("command", _PROD_COMMANDS + _WRITE_COMMANDS + _LAUNCH_COMMANDS)
def test_a_member_shell_command_is_refused(profiles, agent, command):
    verdict = _shell(profiles, agent, command)
    assert verdict.action == TOOL_DENY, command
    assert "governance" in (verdict.reason or "")


@pytest.mark.parametrize("agent", [SWARM_MEMBER_OPEN_AGENT, SWARM_MEMBER_READ_AGENT])
@pytest.mark.parametrize("server,tool", _PROD_MCP + _WRITE_MCP)
def test_a_member_mcp_write_is_refused(profiles, agent, server, tool):
    verdict = _mcp(profiles, agent, server, tool)
    assert verdict.action == TOOL_DENY, (server, tool)
    assert "governance" in (verdict.reason or "")


@pytest.mark.parametrize("command", _READ_COMMANDS)
def test_a_member_read_command_is_not_refused(profiles, command):
    assert _shell(profiles, SWARM_MEMBER_OPEN_AGENT, command).action != TOOL_DENY


@pytest.mark.parametrize("server,tool", _READ_MCP)
def test_a_member_mcp_read_is_not_refused(profiles, server, tool):
    assert _mcp(profiles, SWARM_MEMBER_OPEN_AGENT, server, tool).action != TOOL_DENY


@pytest.mark.parametrize("command", _PROD_COMMANDS + _LAUNCH_COMMANDS)
def test_a_swarm_worker_production_or_launch_command_is_refused(profiles, command):
    assert _shell(profiles, _WORKER, command).action == TOOL_DENY


def test_a_swarm_worker_loses_comms_writes_and_keeps_files_and_commands(profiles):
    for server, tool in _WRITE_MCP[:6]:
        assert _mcp(profiles, _WORKER, server, tool).action == TOOL_DENY, (server, tool)
    assert _mcp(profiles, _WORKER, "prod-api", "example_prod_write_tool").action == TOOL_DENY
    assert _shell(profiles, _WORKER, "cr --parent HEAD^").action != TOOL_DENY
    assert _shell(profiles, _WORKER, "python3 build.py").action != TOOL_DENY


@pytest.mark.parametrize("agent", ["kirocrew", "kirocrew-worker"])
def test_another_agent_conductor_workers_included_is_not_governed(profiles, agent):
    assert _shell(profiles, agent, _PROD_COMMANDS[0]).action != TOOL_DENY
    assert _mcp(profiles, agent, "slack", "post_message").action != TOOL_DENY


def test_a_script_file_is_not_read_by_the_command_rules(profiles):
    """The limit the guide names: the rules read the command, not a file it runs.

    The credential-layer boundary (no production profile in the member's AWS
    config) is the deployment's, not the profile's.
    """
    assert _shell(profiles, SWARM_MEMBER_OPEN_AGENT, "bash ./step.sh").action != TOOL_DENY


# -- a member's own dashboard turn under a live YOLO --


def _event(**fields) -> LLMEvent:
    base = dict(
        kind=EVENT_PERMISSION_REQUEST,
        request_id="req-1",
        child_calls_marked=True,
    )
    base.update(fields)
    return LLMEvent(**base)


_SHELL_EVENT = dict(
    title="Running: aws s3 ls --profile Example-Prod-Profile",
    tool_kind="execute",
    tool_input=json.dumps({"command": "aws s3 ls --profile Example-Prod-Profile"}),
    is_shell=True,
)
_MCP_EVENTS = [
    dict(
        title="example_prod_write_tool",
        tool_kind="other",
        tool_input="{}",
        mcp_server_name="prod-api",
        tool_name="example_prod_write_tool",
        mcp_identity_trusted=True,
    ),
    dict(
        title="post_message",
        tool_kind="other",
        tool_input="{}",
        mcp_server_name="slack",
        tool_name="post_message",
        mcp_identity_trusted=True,
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("fields", [_SHELL_EVENT, *_MCP_EVENTS], ids=["shell", "prod-mcp", "slack"])
async def test_yolo_does_not_answer_a_member_refusal(tmp_path, monkeypatch, profiles, fields):
    monkeypatch.setattr("kiro_crew.security.pinned_builtin_command_ids_for_snapshot", lambda: set())
    builder = MagicMock()
    builder.hooks = profiles
    builder.build_message.return_value = ("hello", None)
    state, client = _make_state(tmp_path, context_builder=builder)
    slot = _make_helper_slot(key="chat-1-swarm-m1")
    from kiro_crew import agent as agent_mod

    agents_dir = agent_mod.kiro_agents_dir_path()
    agents_dir.mkdir(parents=True, exist_ok=True)
    spec = {"name": SWARM_MEMBER_OPEN_AGENT, "tools": ["execute_bash"], "includeMcpJson": False}
    (agents_dir / f"{SWARM_MEMBER_OPEN_AGENT}.json").write_text(json.dumps(spec))
    slot.agent = SWARM_MEMBER_OPEN_AGENT
    state.enable_yolo()
    _set_stream(
        client,
        [_event(**fields), LLMEvent(kind=EVENT_TEXT_CHUNK, text="Done."), _complete_event()],
    )

    with _patch_stats():
        await finished(
            _run_chat(
                state, slot, "hello", _directive_user_origin=True, _directive_owner_origin=True
            ),
            "the member turn completing",
        )

    client.approve_tool.assert_not_called()
    client.reject_tool.assert_called_once()
    assert [m for m in slot.messages if m.get("role") == "permission"] == []


# -- e2e v1: open members run ordinary shell (KAS stamps the shell as run_command) --

_ORDINARY_SHELL = [
    "ls -la members/m1",
    "mkdir -p members/m1/out && echo ok > members/m1/out/note.txt",
    "python3 -c 'print(1)'",
    "grep -rn pattern shared/ | head -20",
    "cat shared/next-run.md | wc -l",
    "aws s3 ls --profile dev",
    "sqlite3 data.db 'select count(*) from t'",
    "git log --oneline -5",
]


@pytest.mark.parametrize("command", _ORDINARY_SHELL)
def test_an_open_member_runs_ordinary_shell_on_either_engine(profiles, command):
    # kiro-cli titles a shell call "Running: <cmd>"; KAS names its tool run_command.
    assert _shell(profiles, SWARM_MEMBER_OPEN_AGENT, command).action != TOOL_DENY
    verdict = profiles.on_tool_call(
        "run_command",
        session_key=_KEY,
        agent=SWARM_MEMBER_OPEN_AGENT,
        command=command,
        is_shell=True,
    )
    assert verdict.action != TOOL_DENY, (command, verdict.reason)


@pytest.mark.parametrize("command", _PROD_COMMANDS[:3] + _LAUNCH_COMMANDS[:2])
def test_run_command_still_refuses_the_production_and_launch_patterns(profiles, command):
    assert _shell(profiles, SWARM_MEMBER_OPEN_AGENT, command).action == TOOL_DENY


@pytest.mark.parametrize("tool", ["run_evaluation", "run_commands", "delete_file", "create_ticket"])
def test_the_write_verb_globs_still_refuse_named_tools(profiles, tool):
    verdict = profiles.on_tool_call(tool, session_key=_KEY, agent=SWARM_MEMBER_OPEN_AGENT)
    assert verdict.action == TOOL_DENY, tool
