"""Claude Code's backgrounded shells in the backend-neutral background-task record.

Read from the recorded ``raw-sdk-background-shell`` fixture (a ``run_in_background``
Bash: its ``task_started``, then between prompts its end), through the same
``raw_sdk_tasks.take`` the transport reader runs.
"""

from __future__ import annotations

import pytest
from acp_frame_replay_harness import CORPUS, read_fixture

from kiro_crew.acp import raw_sdk_tasks
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.types import ACP_BACKEND_CLAUDE, JsonRpcMessage
from kiro_crew.agent_sdk import background_tasks as bt

FIXTURE = CORPUS / "claude" / "raw-sdk-background-shell.jsonl"


@pytest.fixture
def _fresh_store():
    """The store this test starts with: the suite-wide reset gave every test a cold one."""
    return bt.STORE


def _messages() -> list[JsonRpcMessage]:
    _meta, frames = read_fixture(FIXTURE)
    return [JsonRpcMessage.from_dict(frame) for frame in frames]


def _client(session: str) -> AcpClient:
    client = AcpClient(acp_backend=ACP_BACKEND_CLAUDE)
    client._session_id = session
    return client


def _session_of(msgs: list[JsonRpcMessage]) -> str:
    for msg in msgs:
        params = msg.params if isinstance(msg.params, dict) else {}
        if isinstance(params.get("sessionId"), str):
            return params["sessionId"]
    raise AssertionError("the fixture names no session")


def test_a_backgrounded_shell_is_launched_then_ends_with_its_exit_code(_fresh_store):
    msgs = _messages()
    session = _session_of(msgs)
    client = _client(session)
    states: list[str] = []
    _fresh_store.bind(session, "dashboard:x", lambda _sid, task: states.append(task.status))
    for msg in msgs:
        raw_sdk_tasks.take(client, msg)
    [task] = _fresh_store.tasks(session)
    assert task.backend == bt.BACKEND_CLAUDE and task.kind == bt.KIND_SHELL
    assert states[0] == bt.STATUS_LAUNCHED and task.status == bt.STATUS_COMPLETED
    assert task.exit_code == 0 and task.tool_call_id
    # Claude Code offers a client no cancel, move or output.
    wire = task.to_wire("slot")
    assert not wire["can_cancel"] and not wire["can_read_output"]


def test_a_lost_session_ends_its_launched_shells_as_outcome_unknown(_fresh_store):
    msgs = _messages()
    session = _session_of(msgs)
    client = _client(session)
    started = [
        m
        for m in msgs
        if m.method == raw_sdk_tasks.METHOD_CLAUDE_SDK_MESSAGE
        and (m.params or {}).get("message", {}).get("subtype") == "task_started"
    ]
    assert started
    for msg in started:
        raw_sdk_tasks.take(client, msg)
    assert _fresh_store.tasks(session)[0].status == bt.STATUS_LAUNCHED
    raw_sdk_tasks.forget_tasks(client)
    assert _fresh_store.tasks(session)[0].status == bt.STATUS_OUTCOME_UNKNOWN


def test_the_exit_code_is_the_one_reported_after_the_task_name(_fresh_store):
    client = _client("s-exit")

    def sdk(message: dict) -> JsonRpcMessage:
        return JsonRpcMessage.from_dict(
            {
                "jsonrpc": "2.0",
                "method": raw_sdk_tasks.METHOD_CLAUDE_SDK_MESSAGE,
                "params": {"sessionId": "s-exit", "message": {"type": "system", **message}},
            }
        )

    name = "Print exit 7 and then finish successfully"
    raw_sdk_tasks.take(
        client,
        sdk(
            {
                "subtype": "task_started",
                "task_id": "t1",
                "task_type": "local_bash",
                "description": name,
                "is_backgrounded": True,
            }
        ),
    )
    raw_sdk_tasks.take(
        client,
        sdk(
            {
                "subtype": "task_notification",
                "task_id": "t1",
                "status": "completed",
                "summary": f'Background command "{name}" completed (exit code 0)',
            }
        ),
    )
    [task] = _fresh_store.tasks("s-exit")
    assert task.status == bt.STATUS_COMPLETED and task.exit_code == 0


def test_a_late_frame_of_an_earlier_run_does_not_reach_the_record(_fresh_store):
    client = _client("s-late")

    def sdk(message: dict) -> JsonRpcMessage:
        return JsonRpcMessage.from_dict(
            {
                "jsonrpc": "2.0",
                "method": raw_sdk_tasks.METHOD_CLAUDE_SDK_MESSAGE,
                "params": {"sessionId": "s-late", "message": {"type": "system", **message}},
            }
        )

    name = "Run the build"
    start = {"task_type": "local_bash", "description": name, "is_backgrounded": True}
    raw_sdk_tasks.take(
        client, sdk({"subtype": "task_started", "task_id": "t", "run_id": "r1", **start})
    )
    raw_sdk_tasks.take(
        client,
        sdk(
            {
                "subtype": "task_notification",
                "task_id": "t",
                "run_id": "r1",
                "status": "completed",
                "summary": f'Background command "{name}" completed (exit code 0)',
            }
        ),
    )
    raw_sdk_tasks.take(
        client, sdk({"subtype": "task_started", "task_id": "t", "run_id": "r2", **start})
    )
    raw_sdk_tasks.take(
        client,
        sdk(
            {
                "subtype": "task_notification",
                "task_id": "t",
                "run_id": "r2",
                "status": "failed",
                "summary": f'Background command "{name}" failed (exit code 9)',
            }
        ),
    )
    # r1's notification again, late.
    raw_sdk_tasks.take(
        client,
        sdk(
            {
                "subtype": "task_notification",
                "task_id": "t",
                "run_id": "r1",
                "status": "completed",
                "summary": f'Background command "{name}" completed (exit code 0)',
            }
        ),
    )
    [task] = _fresh_store.tasks("s-late")
    assert task.status == bt.STATUS_FAILED and task.exit_code == 9
