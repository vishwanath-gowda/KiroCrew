"""The Swarm panel's Files tab: list and read a run's folders, never outside them."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import swarm_board as sb
from kiro_crew import swarm_files
from kiro_crew.dashboard.handlers import swarm as routes

import test_swarm_routes
from test_swarm_routes import ROOT, _call, _req

#: The route suite's fixture (a stub gateway with the panel gate open), reused as is.
app = test_swarm_routes.app


def _run_with_files(tmp_path: Path) -> Path:
    root = swarm_files.run_root(tmp_path / "ws", ROOT, 1)
    sb.record_brief(
        ROOT, sb.parse_brief({"objective": "o", "done_when": "d", "members_at_start": 2})
    )
    sb.start(ROOT, files=str(root))
    swarm_files.ensure_member(root, "m1")
    swarm_files.ensure_member(root, "m2")
    (root / "shared" / "table.csv").write_text("a,b\n1,2\n")
    (root / "shared" / "docs").mkdir()
    (root / "shared" / "docs" / "plan.md").write_text("# Plan\n")
    (root / "members" / "m1" / "pad.md").write_text("note")
    return root


def _get(app: dict[str, Any], path: str) -> tuple[int, dict[str, Any]]:
    handler = routes.api_chat_swarm_files if "/files" in path else routes.api_chat_swarm_file
    return _call(handler, _req(app["app"], "GET", path))


def test_listing_shows_shared_then_every_member_newest_first(
    app: dict[str, Any], tmp_path: Path
) -> None:
    root = _run_with_files(tmp_path)
    os.utime(root / "shared" / "table.csv", (1, 1))
    status, body = _get(app, "/swarm/files?run=1")
    assert status == 200
    assert body["shared"]["exists"] and body["shared"]["path"] == "shared"
    names = [c["name"] for c in body["shared"]["children"]]
    assert names == ["docs", "table.csv"]  # newest first
    docs = body["shared"]["children"][0]
    assert docs["dir"] and docs["children"][0]["path"] == "shared/docs/plan.md"
    assert set(body["members"]) == {"m1", "m2"}
    assert [c["name"] for c in body["members"]["m1"]["children"]] == ["pad.md"]
    assert body["members"]["m2"]["children"] == []
    assert body["shared"]["children"][1]["size"] == 8


def test_reading_text_images_and_binaries_with_the_cap(
    app: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _run_with_files(tmp_path)
    status, body = _get(app, "/swarm/file?run=1&path=shared/table.csv")
    assert status == 200 and body["kind"] == "text" and body["text"] == "a,b\n1,2\n"
    (root / "shared" / "dot.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 10)
    status, body = _get(app, "/swarm/file?run=1&path=shared/dot.png")
    assert body["kind"] == "image" and body["mime"] == "image/png" and body["data"]
    (root / "shared" / "blob.bin").write_bytes(b"\x00\xff\x00\xfe" * 4)
    status, body = _get(app, "/swarm/file?run=1&path=shared/blob.bin")
    assert body["kind"] == "binary" and "data" not in body
    (root / "shared" / "big.txt").write_text("x" * (swarm_files.PREVIEW_CAP_BYTES + 10))
    status, body = _get(app, "/swarm/file?run=1&path=shared/big.txt")
    assert body["truncated"] is True and len(body["text"]) == swarm_files.PREVIEW_CAP_BYTES
    assert body["size"] == swarm_files.PREVIEW_CAP_BYTES + 10


@pytest.mark.parametrize(
    "path,code",
    [
        ("", "invalid_path"),
        ("../events.jsonl", "path_outside"),
        ("shared/../../x", "path_outside"),
        ("shared/..", "path_outside"),
        ("/etc/passwd", "path_outside"),
        ("~/.ssh/id_rsa", "path_outside"),
        ("C:/x", "path_outside"),
        ("other/x", "path_outside"),
        ("shared/missing.md", "not_a_file"),
        ("shared/docs", "not_a_file"),
        ("shared/out-link", "path_outside"),
        ("shared/linkdir/secret", "path_outside"),
    ],
)
def test_every_way_out_is_refused(
    app: dict[str, Any], tmp_path: Path, path: str, code: str
) -> None:
    root = _run_with_files(tmp_path)
    secret = tmp_path / "secret"
    secret.write_text("nope")
    (root / "shared" / "out-link").symlink_to(secret)
    (root / "shared" / "linkdir").symlink_to(tmp_path)
    status, body = _get(app, f"/swarm/file?run=1&path={path}")
    assert status in (400, 404) and body["code"] == code
    # A link out of the run is not even listed.
    _, listing = _get(app, "/swarm/files?run=1")
    assert {c["name"] for c in listing["shared"]["children"]} == {"docs", "table.csv"}


def test_another_chats_run_and_an_unstarted_run_are_refused(
    app: dict[str, Any], tmp_path: Path
) -> None:
    sb.record_brief(ROOT, sb.parse_brief({"objective": "o", "done_when": "d"}))
    status, body = _get(app, "/swarm/files")
    assert status == 404 and body["code"] == "no_files"
    sb.end_run(ROOT, sb.STATE_STOPPED, "x")
    # A start event naming another chat's folder (a forged board) is not read.
    sb.record_brief(ROOT, sb.parse_brief({"objective": "o", "done_when": "d"}))
    other = swarm_files.run_root(tmp_path / "ws", "chat-other", 1)
    other.mkdir(parents=True)
    sb.start(sb.board_key(ROOT, 2), files=str(other))
    status, body = _get(app, "/swarm/files?run=2")
    assert status == 404 and body["code"] == "no_files"
    status, body = _get(app, "/swarm/file?run=2&path=shared/x")
    assert status == 404 and body["code"] == "no_files"


def test_download_sends_the_whole_file(app: dict[str, Any], tmp_path: Path) -> None:
    root = _run_with_files(tmp_path)
    (root / "shared" / "blob.bin").write_bytes(b"\x00\x01" * 8)
    resp = asyncio.run(
        routes.api_chat_swarm_file(
            _req(app["app"], "GET", "/swarm/file?run=1&path=shared/blob.bin&download=1")
        )
    )
    assert resp.status == 200
    assert "attachment" in resp.headers["Content-Disposition"]
