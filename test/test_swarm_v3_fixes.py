"""The fixes for the v3 build reviews.

The swarm worker's read-only ``kirocrew-core`` allowlist, a retirement a restart
cut between its close and its moves, the daily ceiling failing closed when what it
counts cannot be read, the run-name registry failing closed, and the launcher globs.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_swarm_guardrails import ROOT, _events, _run, _settle_dispatch, _start, env  # noqa: F401

from kiro_crew import swarm_board as sb
from kiro_crew.dashboard.handlers import swarm as routes

# ── ruling 1: the swarm worker's kirocrew-core allowlist ─────────────────


def _install_worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stock: dict) -> dict:
    from kiro_crew import agent as agent_mod
    from kiro_crew.agent_materialization import swarm_agents

    monkeypatch.setattr(agent_mod, "kiro_agents_dir_path", lambda: tmp_path)
    (tmp_path / "kirocrew-worker.json").write_text(json.dumps(stock))
    swarm_agents.install_swarm_worker()
    return json.loads((tmp_path / "kirocrew-swarm-worker.json").read_text())


_STOCK = {
    "name": "kirocrew-worker",
    "tools": [
        "fs_write",
        "execute_bash",
        "*",
        "@kirocrew-core",
        "@kirocrew-work",
        "@kirocrew-computer",
    ],
    "allowedTools": ["@kirocrew-core/learn_add", "@kirocrew-core", "@kirocrew-work/work_report"],
    "mcpServers": {},
}


def test_the_swarm_worker_is_served_exactly_the_core_allowlist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.agent_materialization import swarm_agents
    from kiro_crew.dashboard.handlers.sessions_parts.tool_policy import _policy_answer

    spec = _install_worker(tmp_path, monkeypatch, _STOCK)
    answer = _policy_answer(spec["managedToolPolicy"], spec, spec["name"], None)
    include = {k: sorted(v) for k, v in (answer.get("include") or {}).items()}
    assert include["kirocrew-core"] == sorted(swarm_agents.SWARM_WORKER_CORE_TOOLS)
    # Cron, mate and the desktop are withheld whole; kirocrew-work is served whole.
    for withheld in ("kirocrew-cron", "kirocrew-mate", "kirocrew-computer"):
        assert include[withheld] == []
    assert "kirocrew-work" not in include
    assert "*" not in spec["tools"] and "@kirocrew-core" not in spec["tools"]
    assert "@kirocrew-core/learn_add" not in spec["allowedTools"]


@pytest.mark.parametrize(
    "tool",
    [
        "learn_add",
        "pinned_memory",
        "knowledge_add_document",
        "file_send",
        "update_message",
        "delete_message",
        "monitor_start",
        "browser",
        "send_message",
        "a_tool_added_next_release",
    ],
)
def test_no_other_core_tool_is_served_to_the_swarm_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    from kiro_crew.dashboard.handlers.sessions_parts.tool_policy import _policy_answer

    spec = _install_worker(tmp_path, monkeypatch, _STOCK)
    answer = _policy_answer(spec["managedToolPolicy"], spec, spec["name"], None)
    assert tool not in (answer.get("include") or {})["kirocrew-core"]


def test_the_allowlist_is_read_only() -> None:
    from kiro_crew.agent_materialization import swarm_agents

    writes = ("add", "update", "remove", "send", "pin", "save", "start", "run", "post", "delete")
    for tool in swarm_agents.SWARM_WORKER_CORE_TOOLS:
        assert not any(w in tool.split("_") for w in writes), tool


# ── ruling 2: a retirement a restart cut short ──────────────────────────


def test_a_restart_after_the_retire_intent_finishes_the_retirement(
    env: dict[str, Any],  # noqa: F811
) -> None:
    rt = env["rt"]
    _start(env, members_at_start=2)
    _run(_settle_dispatch(rt))
    row = sb.slots_of(_events())["m1"]
    # The crash window: the intent is on the board, the close ran, no move was written.
    sb.system(
        ROOT,
        "retire",
        slot="m1",
        session=row["session"],
        moves=[[sb.SLOT_FAILED, {"reason": "x"}], [sb.SLOT_PLANNED, {"replacement": True}]],
    )
    rt._retire_pending.clear()  # a fresh process
    rt._roots = {ROOT}
    _run(rt.reconcile_boot())
    events = _events()
    assert sb.slots_of(events)["m1"]["state"] == sb.SLOT_PLANNED
    assert sb.pending_retirements(events) == {}
    assert row["session"] in rt.closed


def test_a_retirement_writes_its_intent_before_the_close(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    rt = env["rt"]
    _start(env, members_at_start=2)
    _run(_settle_dispatch(rt))
    row = sb.slots_of(_events())["m1"]
    seen: list[dict] = []

    async def close(root: str, key: str) -> bool:
        seen.append(sb.pending_retirements(sb.read_events(ROOT)))
        return False

    monkeypatch.setattr(rt, "_close_session", close)
    _run(rt._retire(ROOT, "m1", row["session"], [(sb.SLOT_FAILED, {"reason": "x"})]))
    assert seen and seen[0]["m1"]["session"] == row["session"]
    # Retried: no second intent is written.
    _run(rt._retry_retires())
    assert sum(1 for e in _events() if e.get("kind") == "retire") == 1


# ── ruling 3: the ceiling fails closed ──────────────────────────────────


def test_an_unreadable_setting_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.config import loader

    def broken(*a: Any, **k: Any) -> Any:
        raise OSError("config unreadable")

    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(broken))
    why = routes.ceiling_refusal_text(ROOT, 10.0, what="Start", reserved=0.0)
    assert "setting could not be read" in why
    assert routes.daily_ceiling() == 200000.0  # the panel keeps a figure to show


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(sb, "swarms_root", lambda home=None: tmp_path / "swarms")
    monkeypatch.setattr(routes, "daily_ceiling", lambda **k: 1000.0)
    return tmp_path


def test_an_unreadable_ledger_refuses(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew import work_ledger

    def broken(root: str) -> Any:
        raise OSError("ledger unreadable")

    monkeypatch.setattr(work_ledger, "list_work_items", broken)
    monkeypatch.setattr(routes, "_usage_total", lambda *a, **k: 0.0)
    sb.record_brief(ROOT, sb.parse_brief({"objective": "o", "done_when": "d"}))
    assert "work ledger could not be read" in routes.ceiling_refusal_text(ROOT, what="Start")


def test_an_unreadable_board_refuses(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew import work_ledger

    monkeypatch.setattr(work_ledger, "list_work_items", lambda root: [])
    monkeypatch.setattr(routes, "_usage_total", lambda *a, **k: 0.0)
    sb.record_brief(ROOT, sb.parse_brief({"objective": "o", "done_when": "d"}))
    k2 = str(
        sb.record_brief(ROOT, sb.parse_brief({"objective": "o2", "done_when": "d"}), run="new")[
            "board"
        ]
    )
    sb.events_path(k2).write_text("{ not json\n")
    why = routes.ceiling_refusal_text(ROOT, what="Start", rt=SimpleNamespace(budgets={}))
    assert "board could not be read" in why


def test_an_unreadable_usage_shard_refuses(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew import work_ledger
    from kiro_crew.dashboard.handlers import usage as usage_routes

    monkeypatch.setattr(work_ledger, "list_work_items", lambda root: [])
    shard = home / "2026-12-19.jsonl"
    shard.write_text("{}\n")
    shard.chmod(0)
    monkeypatch.setattr(
        usage_routes, "_shards_in_window", lambda days, until=None, strict=False: [shard]
    )
    sb.record_brief(ROOT, sb.parse_brief({"objective": "o", "done_when": "d"}))
    try:
        if shard.open("rb"):  # running as root: permissions do not bite, skip
            pytest.skip("cannot make an unreadable file here")
    except PermissionError:
        pass
    why = routes.ceiling_refusal_text(ROOT, what="Start", rt=SimpleNamespace(budgets={}))
    assert "usage shard could not be read" in why
    # The lenient reader (other usage pages) still reads it as no rows.
    assert usage_routes.slot_turn_usage(ROOT, 1.0) == []


# ── the run-name registry fails closed ──────────────────────────────────


def test_an_unreadable_name_registry_refuses_a_named_brief(home: Path) -> None:
    (home / "swarms").mkdir(parents=True, exist_ok=True)
    (home / "swarms" / sb.NAMES_FILE_NAME).write_text("{ not json")
    with pytest.raises(sb.SwarmError) as exc:
        sb.record_brief(ROOT, sb.parse_brief({"objective": "o", "done_when": "d", "name": "x"}))
    assert exc.value.code == "registry_unreadable"
    assert sb.run_numbers(ROOT) == []  # nothing was written


def test_a_re_brief_replaces_the_runs_registered_name(home: Path) -> None:
    sb.record_brief(ROOT, sb.parse_brief({"objective": "o", "done_when": "d", "name": "first"}))
    sb.record_brief(
        ROOT, sb.parse_brief({"objective": "o", "done_when": "d", "name": "second"}), run=1
    )
    names = json.loads((home / "swarms" / sb.NAMES_FILE_NAME).read_text())
    assert set(names) == {"second"}


# ── the launcher globs ──────────────────────────────────────────────────

_EXAMPLES = Path(__file__).resolve().parents[1] / "docs" / "guides" / "swarm-denies"


@pytest.mark.parametrize(
    "command",
    [
        "echo `kirocrew cron list`",
        "env\tkirocrew cron add",
        "sh -c 'claude -p hi'",
        'sh -c "codex exec x"',
        "x=$(claude -p hi)",
    ],
)
def test_the_launcher_globs_catch_backticks_tabs_and_sh_c(command: str) -> None:
    import fnmatch

    for name in ("swarm-worker.json", "swarm-member-open.json"):
        deny = json.loads((_EXAMPLES / name).read_text())["commands"]["deny"]
        assert any(fnmatch.fnmatchcase(command, p) for p in deny), (name, command)
