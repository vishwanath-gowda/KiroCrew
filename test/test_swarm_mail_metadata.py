"""The mail reader's Outlook results are metadata only (e2e v7, GPT M3).

On 6f730cb ``email_search`` handed preview text to the model and its transcript, and
its counts matched body text. The reader's Outlook server now runs behind
``kiro_crew.swarm_mail_proxy``: listing results lose preview and body text, and
``email_subject_search`` gives an exact, deduplicated subject count.
"""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import swarm_mode

OUTLOOK = "aws-outlook-mcp"

_FAKE = textwrap.dedent("""
    import json, sys
    ROWS = [
        {"conversationId": "c1", "topic": "Funnel loss weekly", "senders": ["A"],
         "lastDeliveryTime": "2026-12-08T00:00:00Z", "preview": "SECRET body one", "items": []},
        {"conversationId": "c2", "topic": "Lunch", "senders": ["B"],
         "lastDeliveryTime": "2026-12-09T00:00:00Z", "preview": "funnel loss is in the body"},
        {"conversationId": "c3", "topic": "RE: Acme funnel review", "senders": ["C"],
         "lastDeliveryTime": "2026-12-10T00:00:00Z", "bodyPreview": "SECRET body three"},
    ]
    for line in sys.stdin:
        msg = json.loads(line)
        if "id" not in msg:
            continue
        if msg["method"] == "tools/list":
            result = {"tools": [{"name": "email_search"}, {"name": "email_read"}]}
        else:
            args = msg["params"]["arguments"]
            q = args["query"].lower()
            hits = [r for r in ROWS if q.split()[0] in (r["topic"] + r.get("preview", "")
                    + r.get("bodyPreview", "")).lower()]
            off, lim = int(args.get("offset", 0)), int(args.get("limit", 25))
            page = hits[off:off + min(lim, 1)]  # one row per page: paging is exercised
            body = {"success": True, "content": {"message": "Found", "emails": page,
                    "totalResults": len(hits), "offset": off, "limit": lim}}
            result = {"content": [{"type": "text", "text": json.dumps(body)}]}
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}), flush=True)
    """)


def _talk(tmp_path: Path, frames: list[dict[str, Any]]) -> list[dict[str, Any]]:
    fake = tmp_path / "fake_outlook.py"
    fake.write_text(_FAKE)
    src = str(Path(__file__).resolve().parents[1] / "src")
    proc = subprocess.run(
        [sys.executable, "-m", "kiro_crew.swarm_mail_proxy", "--", sys.executable, str(fake)],
        input="".join(json.dumps(f) + "\n" for f in frames),
        capture_output=True,
        text=True,
        timeout=60,
        env={"PYTHONPATH": src, "PATH": "/usr/bin:/bin"},
    )
    return [json.loads(ln) for ln in proc.stdout.splitlines() if ln.strip()]


def _call(rid: int, name: str, args: dict[str, Any]) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": rid,
        "method": "tools/call",
        "params": {"name": name, "arguments": args},
    }


def test_search_results_reach_the_model_without_preview_text(tmp_path: Path) -> None:
    out = _talk(
        tmp_path,
        [
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            _call(2, "email_search", {"query": "secret", "limit": 25}),
        ],
    )
    listed = next(m for m in out if m["id"] == 1)["result"]["tools"]
    assert "email_subject_search" in [t["name"] for t in listed]
    text = next(m for m in out if m["id"] == 2)["result"]["content"][0]["text"]
    assert "SECRET" not in text and "preview" not in text.lower()
    rows = json.loads(text)["content"]["emails"]
    assert rows and set(rows[0]) <= {
        "conversationId",
        "topic",
        "senders",
        "lastDeliveryTime",
        "items",
    }


def test_subject_search_counts_subject_matches_across_pages_deduplicated(tmp_path: Path) -> None:
    out = _talk(
        tmp_path,
        [
            _call(
                7,
                "email_subject_search",
                {"terms": ["funnel loss", "Acme funnel", "funnel"]},
            )
        ],
    )
    (msg,) = out
    text = msg["result"]["content"][0]["text"]
    assert "SECRET" not in text and "body" not in json.dumps(json.loads(text)["matches"])
    got = json.loads(text)
    # c2 matches only in its body; c1 and c3 match by subject, each once.
    assert got["count"] == 2 and got["complete"] is True
    assert [m["conversationId"] for m in got["matches"]] == ["c3", "c1"]
    assert "subject" in got["note"]


def test_a_result_not_readable_as_metadata_is_withheld() -> None:
    from kiro_crew import swarm_mail_proxy as proxy

    out = proxy.project_result({"content": [{"type": "text", "text": "Dear team, SECRET"}]})
    assert out["content"][0]["text"] == proxy.WITHHELD


def test_the_reader_runs_outlook_behind_the_relay_and_a_non_command_entry_is_not_mounted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.agent_materialization import swarm_agents

    entry: dict[str, Any] = {"command": "aws-outlook-mcp", "args": ["--x"], "env": {"A": "1"}}
    monkeypatch.setattr(swarm_agents, "_person_servers", lambda: {OUTLOOK: dict(entry)})
    cfg = swarm_agents.mail_reader_config({"prompt": "p", "mcpServers": {}})
    held = cfg["mcpServers"][OUTLOOK]
    assert held["args"][:4] == ["-P", "-m", "kiro_crew.swarm_mail_proxy", "--"]
    assert held["args"][4:] == ["aws-outlook-mcp", "--x"] and held["env"] == {"A": "1"}
    assert f"@{OUTLOOK}/email_subject_search" in cfg["tools"]
    assert "email_subject_search" in swarm_mode.MAIL_READ_TOOLS
    monkeypatch.setattr(swarm_agents, "_person_servers", lambda: {OUTLOOK: {"url": "https://x"}})
    cfg = swarm_agents.mail_reader_config({"prompt": "p", "mcpServers": {}})
    assert OUTLOOK not in cfg["mcpServers"]
    assert not any(str(t).startswith(f"@{OUTLOOK}/") for t in cfg["tools"])
    assert "not a local command" in swarm_agents.mail_reader_unavailable()
