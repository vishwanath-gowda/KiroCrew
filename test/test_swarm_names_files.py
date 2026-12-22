"""Swarm mode: members' chosen names, their folders, and the YOLO / Trust all auto-start."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import swarm_board as sb
from kiro_crew import swarm_files

ROOT = "chat-1-swarm"
T0 = time.time()


def _running(home: Path, n: int = 3) -> None:
    sb.record_brief(
        ROOT,
        sb.parse_brief({"objective": "o", "done_when": "d", "members_at_start": n}),
        home=home,
        now=T0,
    )
    sb.start(ROOT, home=home, now=T0 + 1, files=str(home / "files" / "run-1"))
    for i in range(1, n + 1):
        sid = f"m{i}"
        sb.transition(ROOT, sid, sb.SLOT_DISPATCHING, home=home, attempt=f"a{i}")
        sb.transition(ROOT, sid, sb.SLOT_DISPATCHED, home=home, session=f"s{i}")
        sb.transition(ROOT, sid, sb.SLOT_SEEDED, home=home)


# ── names ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "name,code",
    [
        ("A", "invalid_name"),
        ("x", "invalid_name"),
        ("Ada", "invalid_name"),
        ("ada-", "invalid_name"),
        ("a--b", "invalid_name"),
        ("9lives", "invalid_name"),
        ("a" * 21, "invalid_name"),
        ("ada lovelace", "invalid_name"),
        ("person", "invalid_name"),
        ("facilitator", "invalid_name"),
        ("kiro-crew", "invalid_name"),
        ("m2", "invalid_name"),
        ("c1", "invalid_name"),
        (None, "invalid_name"),
        (7, "invalid_name"),
    ],
)
def test_a_bad_or_impersonating_name_is_refused(tmp_path: Path, name: Any, code: str) -> None:
    _running(tmp_path)
    with pytest.raises(sb.SwarmError) as exc:
        sb.name_member(ROOT, "s1", name, home=tmp_path)
    assert exc.value.code == code
    assert sb.names_of(sb.read_events(ROOT, tmp_path)) == {}


def test_a_name_is_unique_in_the_run_kept_and_shown(tmp_path: Path) -> None:
    _running(tmp_path)
    assert sb.name_member(ROOT, "s1", "ada", home=tmp_path) == "ada"
    with pytest.raises(sb.SwarmError) as exc:
        sb.name_member(ROOT, "s2", "ada", home=tmp_path)
    assert exc.value.code == "name_taken"
    assert sb.name_member(ROOT, "s2", "grace", home=tmp_path) == "grace"
    assert sb.name_member(ROOT, "s1", "ada", home=tmp_path) == "ada"  # same name: no-op
    with pytest.raises(sb.SwarmError) as exc:
        sb.name_member(ROOT, "s1", "lin", home=tmp_path)
    assert exc.value.code == "name_set"
    # A restart reads the board again: the names are on it.
    events = sb.read_events(ROOT, tmp_path)
    assert sb.names_of(events) == {"m1": "ada", "m2": "grace"}
    assert [e["kind"] for e in events].count("named") == 2
    for k in ("s1", "s2", "s3"):
        sb.join(ROOT, k, home=tmp_path)
    sb.post(ROOT, "m1", "finding", {"finding": "f1", "text": "x"}, home=tmp_path)
    sb.post(ROOT, "m1", "post", {"thread": "t1", "text": "hello @grace"}, home=tmp_path)
    ev, events = sb.post(ROOT, "m1", "propose", {"text": "done", "cites": {"f1": 1}}, home=tmp_path)
    sb.post(ROOT, "m2", "endorse", {"proposal": ev["proposal"]}, home=tmp_path)
    view = sb.board_view(sb.read_events(ROOT, tmp_path), time.time())
    assert view["threads"][0]["posts"][0]["who"] == "ada"
    assert view["findings"][0]["latest"]["who"] == "ada"
    (prop,) = view["proposals"]
    assert prop["by"] == "ada" and prop["endorsed_by"] == ["grace"]
    rows = {r["slot"]: r for r in view["slots"]}
    assert rows["m1"]["name"] == "ada" and rows["m3"].get("name") is None
    assert rows["m1"]["folder"].endswith("/members/m1")
    assert view["shared_folder"].endswith("run-1/shared")


def test_mentions_and_wakes_use_the_chosen_name(tmp_path: Path) -> None:
    _running(tmp_path)
    sb.name_member(ROOT, "s1", "ada", home=tmp_path)
    sb.name_member(ROOT, "s2", "grace", home=tmp_path)
    for k in ("s1", "s2", "s3"):
        sb.join(ROOT, k, home=tmp_path)
    ev, events = sb.post(ROOT, "m1", "post", {"thread": "t1", "text": "@grace look"}, home=tmp_path)
    targets = sb.wake_targets(events, ev)
    assert set(targets) == {"m2"}
    assert targets["m2"][0] == f"ada mentioned you in post t1 (#{ev['seq']})"
    ev, events = sb.post(ROOT, "m1", "post", {"thread": "t2", "text": "@m3 look"}, home=tmp_path)
    assert set(sb.wake_targets(events, ev)) == {"m3"}  # a slot id still reaches an unnamed one


def test_the_seed_asks_for_a_name_and_names_both_folders() -> None:
    text = sb.member_prompt(
        {"objective": "o", "done_when": "d"},
        "m1",
        scratch="/w/run-1/members/m1",
        shared="/w/run-1/shared",
    )
    assert "You are member m1" not in text and "name=<your name>" in text
    assert "/w/run-1/members/m1" in text and "/w/run-1/shared" in text
    assert "only inside these two folders" in text


# ── folders ──────────────────────────────────────────────────────────────


def test_member_and_shared_folders_and_the_delete_guard(tmp_path: Path) -> None:
    root = swarm_files.run_root(tmp_path, "chat-1-swarm", 2)
    assert root == tmp_path / "swarm-runs" / "chat-1-swarm" / "run-2"
    mine, shared = swarm_files.ensure_member(root, "m1")
    assert mine.is_dir() and shared.is_dir() and mine == root / "members" / "m1"
    (shared / "notes.md").write_text("x")
    with pytest.raises(ValueError):
        swarm_files.member_dir(root, "../etc")
    other = tmp_path / "keep"
    other.mkdir()
    assert swarm_files.delete_chat_files("chat-1-swarm", [str(other), str(root)]) == [str(root)]
    assert not root.exists() and other.exists()
    assert not (tmp_path / "swarm-runs" / "chat-1-swarm").exists()
    # Another chat's run root is never removed.
    theirs = swarm_files.run_root(tmp_path, "chat-2", 1)
    theirs.mkdir(parents=True)
    assert swarm_files.delete_chat_files("chat-1-swarm", [str(theirs)]) == []
    assert theirs.exists()


def test_the_read_only_member_writes_only_in_its_folder_and_the_shared_one(
    tmp_path: Path,
) -> None:
    from kiro_crew.acp.spec_tools_allowlists import spec_write_globs
    from kiro_crew.agent_materialization import swarm_agents
    from kiro_crew.platform import allowed_paths

    root = swarm_files.run_root(tmp_path, "chat-1-swarm", 1)
    mine, shared = swarm_files.ensure_member(root, "m1")
    swarm_files.ensure_member(root, "m2")
    globs = spec_write_globs(swarm_agents.member_config(False), str(mine))
    assert globs is not None
    ok = [mine / "pad.md", mine / "sub" / "x.txt", shared / "table.csv"]
    refused = [
        root / "members" / "m2" / "theirs.md",
        root / "loose.md",
        tmp_path / "elsewhere.md",
        Path("/etc/passwd"),
        root / "shared-not" / "x",
    ]
    for p in ok:
        assert allowed_paths.covered(globs, str(p)), p
    for p in refused:
        assert not allowed_paths.covered(globs, str(p)), p
    # The open member's entries only pre-answer those writes; nothing else is confined.
    assert spec_write_globs(swarm_agents.member_config(True), str(mine)) is None
