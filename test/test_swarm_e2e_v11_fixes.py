"""The fixes for the end-user (e2e) v11 parity reports.

Opus N38: a "say nothing" wake was followed by the empty-response recovery, so the
person got a message anyway. The orchestrator now has nothing_to_do, and the wake and
skill tell it to use it. GPT N4: under evidence=lines an endorsement that names an
uncited number counted; it no longer does, and members are told to challenge.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_swarm_e2e_v1_fixes import _usage
from test_swarm_e2e_v7_fixes import _real_hold
from test_swarm_e2e_v8_fixes import _post, _status, _two_joined
from test_swarm_guardrails import ROOT, _run
from test_swarm_guardrails import env  # noqa: F401

from kiro_crew import swarm_board as sb


def test_the_orchestrator_can_end_a_say_nothing_wake_quietly(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from kiro_crew.agent_materialization import swarm_agents
    from kiro_crew.dashboard.session_directive_apply_slot import _nothing_to_do

    assert "@kirocrew-core/nothing_to_do" in swarm_agents.FACILITATOR_ALLOWED
    # A Swarm wake is a gateway turn: the quiet end is applied and ends the turn.
    out = _nothing_to_do(
        {}, producer_is_user_facing=False, producer_is_self_wake=False, producer_is_channel=False
    )
    assert out.ends_turn
    # Conductor mode's rule is unchanged: a turn a person opened still owes a reply.
    from kiro_crew.dashboard.session_directive_apply_slot import _DirectiveDenied

    with pytest.raises(_DirectiveDenied):
        _nothing_to_do(
            {}, producer_is_user_facing=True, producer_is_self_wake=False, producer_is_channel=False
        )
    # The reminder that may ask for silence names the quiet end.
    rt, woke, _ = _real_hold(env, monkeypatch)

    for _ in range(20):
        env["clock"][0] += 15
        _run(rt.tick_root(ROOT))
    reminder = [w for w in woke if "still held" in w]
    assert reminder and "call nothing_to_do and write no text" in reminder[0]


def test_an_endorsement_naming_an_uncited_number_does_not_count(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    _usage(monkeypatch)
    _two_joined(env, evidence="lines")
    _post("m1", "finding", finding="rate", text="80% of list loss")
    p1 = _post("m1", "propose", text="top-200 is 80%", cites={"rate": 1}, citations=["a.md:13-14"])
    _post("m2", "cite_read", proposal=p1["proposal"], path="a.md", lines="13-14")
    _post(
        "m2",
        "endorse",
        proposal=p1["proposal"],
        text="Endorse; the 80% figure is from line 15, outside the cited ranges.",
    )
    row = _status(p1["proposal"])
    assert row["status"] != "accepted" and row["counted_endorsers"] == []
    assert row["uncited_endorsements"][0]["by"] == "m2"
    # A plain endorsement after the author adds the citation counts.
    p2 = _post("m1", "propose", text="top-200 is 80%", cites={"rate": 1}, citations=["a.md:13-15"])
    _post("m2", "cite_read", proposal=p2["proposal"], path="a.md", lines="13-15")
    _post("m2", "endorse", proposal=p2["proposal"], text="all numbers cited")
    assert _status(p2["proposal"])["status"] == "accepted"


def test_without_evidence_lines_endorsement_text_is_not_read(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    _usage(monkeypatch)
    _two_joined(env)
    _post("m1", "finding", finding="rate", text="x")
    p1 = _post("m1", "propose", text="d", cites={"rate": 1})
    _post("m2", "endorse", proposal=p1["proposal"], text="one number is uncited, fine")
    assert _status(p1["proposal"])["status"] == "accepted"


def test_the_member_prompt_says_to_challenge_an_uncited_number() -> None:
    brief = {"objective": "o", "done_when": "d", "evidence": "lines"}
    text = sb.member_prompt(brief, "m1")
    assert "challenge it (naming the number) instead of endorsing" in text
    assert "adding the citation" in text
    assert "naming the number" not in sb.member_prompt({"objective": "o", "done_when": "d"}, "m1")
