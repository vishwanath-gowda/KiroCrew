"""Fixes for the live smoke on a256c83 (a swarm host copy): D3 masks never applied to a
member (B1), only the first member attested (B2), Block AWS denies dropped by the
profile re-copy (B3) and a budget hold on the default reserve (B4)."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

import pytest
from governance_chokepoints_helpers import _install, _isolate  # noqa: F401
from test_swarm_board_gate2 import _State, homes, profiles  # noqa: F401
from test_swarm_board_gate2 import _Slot as _MaskSlot
from test_swarm_member_denies import _mcp, _shell
from test_swarm_routes import app  # noqa: F401
from test_swarm_routes import _req

from kiro_crew import swarm_board as sb
from kiro_crew import swarm_mode, swarm_sandbox
from kiro_crew.acp import launch
from kiro_crew.agent_materialization import swarm_agents
from kiro_crew.dashboard import swarm_runtime as srt
from kiro_crew.dashboard.handlers import swarm as routes
from kiro_crew.hooks import TOOL_DENY, HookManager
from kiro_crew.platform import governance_profiles as gp
from kiro_crew.platform.interfaces import SpawnIdentity

# ── B1: the spawn identity's ``dashboard:`` key finds the member ──────────

TITLE = "swarm 2620 m1 attempt 1"


@pytest.fixture
def member_rt(monkeypatch: pytest.MonkeyPatch) -> Any:
    """A runtime whose slot table is keyed the way the dashboard keys it: bare slot names."""
    state = _State({"chat-67-1797982620": _MaskSlot(swarm_mode.SWARM_MEMBER_OPEN_AGENT, TITLE)})
    rt = type("RT", (), {"state": state, "index": {}})()
    monkeypatch.setattr(srt, "_RUNTIME", rt)
    return rt


def test_masks_apply_through_resolve_swarm_masks_with_the_real_key(
    member_rt: Any, homes: dict[str, Path], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    import kiro_crew.sandbox as sandbox

    monkeypatch.setattr(sandbox, "credential_mask_applies", lambda mode: True)
    files = homes["files"]
    swarm_sandbox.expect_member(TITLE, swarm_sandbox.MemberPlace(files=str(files), slot="m1"))
    try:
        # The key client_start passes: the provider's ``dashboard:<slot>``.
        out = launch.resolve_swarm_masks(
            SpawnIdentity("dashboard:chat-67-1797982620"), "auto", (), str(files / "members/m1")
        )
    finally:
        swarm_sandbox.forget_member(TITLE)
    assert out is not None
    hidden, readonly, writable, exposed = out
    assert os.path.realpath(homes["home"]) in hidden
    assert any(p == os.path.realpath(files / "board") for p in readonly)
    assert any(p == os.path.realpath(files / "members" / "m1") for p in writable)
    assert any(p == os.path.realpath(files / "shared") for p in writable)
    assert os.path.realpath(homes["home"] / ".aws" / "config") in exposed
    # Another chat's session stays an ordinary spawn.
    assert launch.resolve_swarm_masks(SpawnIdentity("dashboard:chat-99-1"), "auto") is None


def test_the_interpreters_import_folders_reopen_but_never_the_data_home(
    homes: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    import sys

    # A runtime farm: a site-packages of links into a package cache under the home.
    cache = homes["home"] / "pkg-cache" / "pydantic-2" / "site-packages"
    (cache / "pydantic").mkdir(parents=True)
    farm = homes["home"] / "farm" / "site-packages"
    farm.mkdir(parents=True)
    # Through a second link, as a farm's ``python3.12 -> cache`` entry is.
    (homes["home"] / "farm" / "cache-link").symlink_to(cache)
    (farm / "pydantic").symlink_to(homes["home"] / "farm" / "cache-link" / "pydantic")
    workspace = homes["data"] / "workspace"
    monkeypatch.setattr(sys, "path", [str(workspace), str(farm), str(homes["home"])])
    monkeypatch.setenv("LD_LIBRARY_PATH", "")
    roots = swarm_sandbox._import_roots()
    assert os.path.realpath(farm) in roots and os.path.realpath(cache) in roots
    # The folder the second link sits in is visible too, or the path cannot resolve.
    assert os.path.realpath(homes["home"] / "farm") in roots
    assert not any(r.startswith(os.path.realpath(homes["data"])) for r in roots)
    assert os.path.realpath(homes["home"]) not in roots
    masks = swarm_sandbox.masks_for(swarm_sandbox.MemberPlace(files=str(homes["files"]), slot="m1"))
    assert any(os.path.realpath(cache).startswith(p) for p in masks.readonly_dirs)
    assert not any(p.startswith(os.path.realpath(workspace / "swarm-runs" / "chat-1" / "run-1"))
                   for p in masks.readonly_dirs)


# ── B2: every member's board call is attested, not only the first ─────────


def test_every_member_of_a_run_is_attested_by_its_own_token(
    app: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from multidict import CIMultiDict

    import kiro_crew.session_token_sig as sig

    tokens = {f"tok-m{i}": f"dashboard:chat-{60 + i}-1" for i in range(1, 4)}
    monkeypatch.setattr(sig, "verify_session_token", lambda t: tokens.get(t, ""))

    def req_for(key: str, token: str) -> Any:
        base = _req(app["app"], "POST", "/api/swarm/member", {"op": "read"})
        headers = CIMultiDict(base.headers)
        headers["X-Session-Key"] = key
        headers["X-Session-Token"] = token
        req = base.clone(headers=headers)
        req["peer_verified"] = None  # no kernel peer match: a pooled board server's call
        return req

    for token, key in tokens.items():
        # Both spellings the route sees: the stub's ``dashboard:`` key and the bare one.
        assert routes.member_caller_attested(req_for(key, token)), key
        assert routes.member_caller_attested(req_for(key.removeprefix("dashboard:"), token))
    # A member presenting another member's key with its own token, or no token, is not.
    assert not routes.member_caller_attested(req_for("dashboard:chat-62-1", "tok-m1"))
    assert not routes.member_caller_attested(req_for("dashboard:chat-62-1", ""))
    assert not routes.member_caller_attested(req_for("dashboard:chat-62-1", "forged"))


# ── B3: a re-copy of the run's profile keeps its Block AWS denies ─────────


@pytest.mark.parametrize("open_tools", [True, False])
def test_the_heartbeat_re_copy_keeps_block_aws_denies(
    profiles: HookManager, open_tools: bool, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    name = swarm_agents.install_run_member_spec((), open_tools=open_tools, block_aws=True)
    events = [{"kind": "start", "member_agent": name}]
    monkeypatch.setattr(sb, "run_state", lambda ev, *a: sb.STATE_RUNNING)
    monkeypatch.setattr(sb, "start_event", lambda ev: ev[0])
    monkeypatch.setattr(sb, "brief_of", lambda ev: {"block_aws": True})
    rt = type("RT", (), {"_events": {"root": ((0, 0), events)}})()
    asyncio.run(srt.SwarmRuntime._remirror_run_profiles(rt))  # type: ignore[arg-type]
    gp.poll_profiles_fresh()
    gate = HookManager()
    assert _mcp(gate, name, "creds-agent", "get_aws_creds").action == TOOL_DENY
    for command in ("aws sts get-caller-identity --profile dev", "ada credentials print", "aws s3 ls"):
        assert _shell(gate, name, command).action == TOOL_DENY, command
    # The run's base is kept: a read-only run is never re-copied from the open member.
    stem = gp._store().snapshot().by_bind.get(("task", name))
    base = swarm_mode.SWARM_MEMBER_OPEN_AGENT if open_tools else swarm_mode.SWARM_MEMBER_READ_AGENT
    assert stem and stem.startswith(gp._store().snapshot().by_bind[("task", base)])


def test_an_open_runs_re_copy_adds_no_aws_denies(profiles: HookManager) -> None:  # noqa: F811
    name = swarm_agents.install_run_member_spec(("x",), open_tools=True, block_aws=False)
    assert swarm_agents.mirror_run_deny_profile(name, block_aws=False)
    gp.poll_profiles_fresh()
    assert _mcp(HookManager(), name, "creds-agent", "get_aws_creds").action != TOOL_DENY
    # A stock member is not a run's own spec: nothing is re-copied onto it.
    assert not swarm_agents.mirror_run_deny_profile(swarm_mode.SWARM_MEMBER_OPEN_AGENT)


# ── B4: the reserve is the run model's, and a seed turn is never cut ──────

HAIKU = "claude-haiku-5.5"


@pytest.fixture
def haiku(monkeypatch: pytest.MonkeyPatch) -> None:
    """Haiku as the smoke measured it: about 0.204 credits per active member-minute,
    turns of about 0.2 credits."""
    monkeypatch.setattr(srt, "_MODEL_TURNS", {})
    monkeypatch.setattr(srt, "_MODEL_TURN_COSTS", {})
    for i in range(8):
        srt.record_member_turn(HAIKU, f"m{i}", f"t{i}", 1000.0 + i, 0.2, 0.2 / (0.204 / 60))


def test_the_reserve_is_sized_from_the_model_rate(haiku: None) -> None:
    ledger = srt._Budget({})
    assert ledger.reserve() == pytest.approx(1.3)  # no model yet: the brief's floors
    ledger.model = HAIKU
    rate = srt.model_rate(HAIKU)
    assert rate == pytest.approx(0.204 / 60)
    assert ledger.reserve() == pytest.approx(0.2 + rate * 16, rel=1e-3)
    # A streaming backend's observed step still raises it.
    ledger.margin_seen = 0.9
    assert ledger.reserve() == pytest.approx(0.9 + rate * 16, rel=1e-3)


def test_three_haiku_members_start_and_work_under_five_credits(haiku: None) -> None:
    brief = sb.parse_brief(
        {"objective": "o", "done_when": "d", "members_at_start": 3, "budget_credits": 5}
    )
    rate = srt.model_rate(HAIKU)
    assert srt.smallest_budget(brief, 0.0, rate, HAIKU) < 1.5
    ledger = srt._Budget(brief.as_dict())
    ledger.model = HAIKU
    # Three seed turns 110 s in (the smoke's 1.13 in flight), one allowance unspent.
    for key in ("m1", "m2", "m3"):
        ledger.observe(key, 0.0, 0.0, estimate=True)
        ledger.observe(key, 0.0, 110.0, estimate=True)
    assert sum(ledger.in_flight.values()) == pytest.approx(3 * 110 * rate)
    assert not sb.must_drain(
        budget=5.0,
        settled=0.17,
        in_flight=ledger.in_flight.values(),
        reserve=ledger.reserve(),
        running=3,
        allowance_unspent=1.0,
    )


def test_a_fresh_gateway_starts_three_haiku_members_under_five_credits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # No Haiku turn settled yet: the table default decides.
    monkeypatch.setattr(srt, "_MODEL_TURNS", {})
    monkeypatch.setattr(srt, "_MODEL_TURN_COSTS", {})
    brief = sb.parse_brief(
        {"objective": "o", "done_when": "d", "members_at_start": 3, "budget_credits": 5}
    )
    assert srt.smallest_budget(brief, 0.0, srt.model_rate(HAIKU), HAIKU) < 2.5
    ledger = srt._Budget(brief.as_dict())
    ledger.model = HAIKU
    for key in ("m1", "m2", "m3"):
        ledger.observe(key, 0.0, 0.0, estimate=True)
        ledger.observe(key, 0.0, 110.0, estimate=True)
    assert not sb.must_drain(
        budget=5.0,
        settled=0.0,
        in_flight=ledger.in_flight.values(),
        reserve=ledger.reserve(),
        running=3,
        allowance_unspent=1.0,
    )


def test_a_seed_turn_is_never_cancelled_on_an_estimate(monkeypatch: pytest.MonkeyPatch) -> None:
    import kiro_crew.dashboard.chat_handlers as ch

    stopped: list[str] = []

    async def stop(state: Any, slot: Any, **kw: Any) -> None:
        stopped.append(slot.key)

    monkeypatch.setattr(ch, "stop_slot_turn", stop)
    slots = {}
    for key in ("seed", "later"):
        s = type("S", (), {"key": key, "running": True, "_approval_futures": {}})()
        slots[key] = s
    state = type("St", (), {"get_slot": lambda self, k: slots.get(k)})()
    rt = srt.SwarmRuntime(state)
    ledger = srt._Budget({})
    ledger.turns = {"seed": [[0.0, 0.4]], "later": [[0.0, 0.2], [60.0, 0.3]]}
    rt.budgets["root"] = ledger

    async def events(root: str) -> list[dict[str, Any]]:
        return []

    monkeypatch.setattr(rt, "events", events)
    monkeypatch.setattr(sb, "budget_of", lambda ev: 5.0)
    asyncio.run(rt._drain("root", ["seed", "later"]))
    assert stopped == ["later"]
    assert "seed" in rt._spared
    # Once the settled spend alone reaches the budget, a seed turn is stopped too.
    rt._spared.clear()
    stopped.clear()
    ledger.settled = 5.0
    rt._draining.clear()
    asyncio.run(rt._drain("root", ["seed"]))
    assert stopped == ["seed"]


# ── F2/R4: members are told creds-agent is the route ──────────────────────


def test_members_are_told_creds_agent_is_the_aws_route() -> None:
    prompt = sb.member_prompt(sb.parse_brief({"objective": "o", "done_when": "d"}).as_dict(), "m1")
    assert "through creds-agent" in prompt
    assert "credential_process profiles do not work inside a member" in prompt
    lines = sb.parse_brief({"objective": "o", "done_when": "d"}).text_lines()
    assert any(ln.startswith("AWS: open: members get credentials through creds-agent") for ln in lines)
