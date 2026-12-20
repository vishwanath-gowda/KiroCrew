"""The Swarm mode mail reader's Outlook server, held to metadata (e2e v7, GPT M3).

``python -m kiro_crew.swarm_mail_proxy -- <command> [args...]`` starts the person's
Outlook MCP server as a child and relays newline-delimited JSON-RPC both ways. Two
things change on the way:

- A listing tool's result (``email_search``, ``email_inbox``) is projected to message
  metadata (ids, subject, dates, senders) before it reaches the model or its
  transcript: preview and body text never leave this process. A result that is not
  readable as JSON is withheld.
- ``email_subject_search`` is added: it pages ``email_search`` for each term, keeps
  only rows whose subject holds a term (the server also matches body text, so the
  filter is done here and the result says so) and deduplicates, so its count is a
  subject count.

Standard library only: it starts as an MCP server does, beside the mail reader.
"""

from __future__ import annotations

import json
import queue
import subprocess
import sys
import threading
from typing import IO, Any, Final

#: The Outlook tools whose results list messages, and so are projected.
LISTING_TOOLS: Final[frozenset[str]] = frozenset({"email_search", "email_inbox"})
SUBJECT_TOOL: Final[str] = "email_subject_search"
#: Keys a message row keeps; everything else (preview, body, snippet) is dropped.
META_KEYS: Final[frozenset[str]] = frozenset(
    {
        "id",
        "itemId",
        "messageId",
        "internetMessageId",
        "conversationId",
        "topic",
        "subject",
        "lastDeliveryTime",
        "receivedDateTime",
        "sentDateTime",
        "dateTimeReceived",
        "date",
        "senders",
        "from",
        "sender",
        "unreadCount",
        "hasAttachments",
        "importance",
        "folder",
        "items",
    }
)
#: Keys that hold message text wherever they appear.
TEXT_KEYS: Final[frozenset[str]] = frozenset(
    {"preview", "bodyPreview", "body", "uniqueBody", "snippet", "bodyText", "html", "text"}
)
#: A row is a message (or conversation) row when it has one of these.
_ROW_KEYS: Final[frozenset[str]] = frozenset(
    {"conversationId", "itemId", "messageId", "topic", "subject"}
)
PAGE: Final[int] = 250
#: Pages read per term. shortcut: 20 x 250 rows per term; raise if a mailbox holds more.
MAX_PAGES: Final[int] = 20
WITHHELD: Final[str] = (
    "Kiro Crew withheld this result: the mail reader sees message metadata only, and "
    "this result was not readable as metadata."
)
SUBJECT_TOOL_SPEC: Final[dict[str, Any]] = {
    "name": SUBJECT_TOOL,
    "description": (
        "Count and list messages whose SUBJECT contains any of the terms "
        "(case-insensitive), deduplicated by conversation id, with every page read. "
        "Returns metadata only (ids, subject, date, senders), never body text."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "terms": {"type": "array", "items": {"type": "string"}, "minItems": 1},
            "folder": {"type": "string"},
            "startDate": {"type": "string", "description": "YYYY-MM-DD"},
            "endDate": {"type": "string", "description": "YYYY-MM-DD"},
            "limit": {"type": "number", "description": "rows listed (default 25, max 100)"},
        },
        "required": ["terms"],
        "additionalProperties": False,
    },
}


def project(obj: Any) -> Any:
    """*obj* with every message row cut to :data:`META_KEYS` and text keys dropped."""
    if isinstance(obj, list):
        return [project(v) for v in obj]
    if not isinstance(obj, dict):
        return obj
    row = any(k in obj for k in _ROW_KEYS)
    return {
        k: project(v) for k, v in obj.items() if k not in TEXT_KEYS and (not row or k in META_KEYS)
    }


def project_result(result: Any) -> Any:
    """A ``tools/call`` result with each text block projected (or withheld)."""
    if not isinstance(result, dict):
        return result
    out = dict(result)
    if "structuredContent" in out:
        out["structuredContent"] = project(out["structuredContent"])
    blocks = []
    for block in out.get("content") or []:
        if isinstance(block, dict) and block.get("type") == "text":
            try:
                text = json.dumps(project(json.loads(str(block.get("text") or ""))))
            except ValueError:
                text = str(block.get("text") or "")[:300] if out.get("isError") else WITHHELD
            blocks.append({"type": "text", "text": text})
        elif isinstance(block, dict) and block.get("type") in ("image", "resource", "audio"):
            continue
        else:
            blocks.append(block)
    out["content"] = blocks
    return out


def _emails(payload: Any) -> tuple[list[dict[str, Any]], int | None]:
    """The rows of one ``email_search`` answer and its total, read loosely."""
    if isinstance(payload, dict):
        content = payload.get("content")
        inner: dict[str, Any] = content if isinstance(content, dict) else payload
        rows = inner.get("emails") or inner.get("messages") or inner.get("value") or []
        total = inner.get("totalResults")
        return [r for r in rows if isinstance(r, dict)], (
            int(total) if isinstance(total, (int, float)) else None
        )
    if isinstance(payload, list):
        return [r for r in payload if isinstance(r, dict)], None
    return [], None


def subject_search(call: Any, args: dict[str, Any]) -> dict[str, Any]:
    """Run :data:`SUBJECT_TOOL` with *call(tool, arguments) -> parsed payload*."""
    terms = [str(t).strip() for t in args.get("terms") or [] if str(t).strip()]
    if not terms:
        raise ValueError("terms must hold at least one non-empty term")
    limit = max(1, min(100, int(args.get("limit") or 25)))
    extra = {k: args[k] for k in ("folder", "startDate", "endDate") if args.get(k)}
    found: dict[str, dict[str, Any]] = {}
    scanned = 0
    complete = True
    low = [t.lower() for t in terms]
    for term in terms:
        offset = 0
        for _ in range(MAX_PAGES):
            rows, total = _emails(
                call("email_search", {"query": term, "limit": PAGE, "offset": offset, **extra})
            )
            scanned += len(rows)
            for row in rows:
                subject = str(row.get("topic") or row.get("subject") or "")
                if any(t in subject.lower() for t in low):
                    key = str(row.get("conversationId") or row.get("id") or subject)
                    found.setdefault(key, project(row))
            offset += len(rows)
            if not rows or (offset >= total if total is not None else len(rows) < PAGE):
                break
        else:
            complete = False

    def _when(r: dict[str, Any]) -> str:
        return str(r.get("lastDeliveryTime") or r.get("receivedDateTime") or "")

    listed = sorted(found.values(), key=_when, reverse=True)[:limit]
    return {
        "count": len(found),
        "unit": "unique conversations whose subject contains a term",
        "terms": terms,
        "rows_scanned": scanned,
        "complete": complete,
        "note": (
            "email_search also matches body text, so Kiro Crew read every page and "
            "kept only rows whose subject holds a term; previews and bodies are not "
            "returned."
            + (
                ""
                if complete
                else f" Stopped after {MAX_PAGES} pages for a term: the count is a floor."
            )
        ),
        "matches": listed,
    }


class _Proxy:
    def __init__(self, child: subprocess.Popen[bytes], out: IO[bytes]) -> None:
        self.child = child
        self.out = out
        self.out_lock = threading.Lock()
        self.in_lock = threading.Lock()
        self.tracked: dict[Any, str] = {}
        self.listing: set[Any] = set()
        self.internal: dict[str, queue.Queue[dict[str, Any]]] = {}
        self.seq = 0
        self.lock = threading.Lock()
        self.workers: list[threading.Thread] = []

    def emit(self, msg: dict[str, Any]) -> None:
        with self.out_lock:
            self.out.write(json.dumps(msg).encode() + b"\n")
            self.out.flush()

    def to_child(self, raw: bytes) -> None:
        assert self.child.stdin is not None
        with self.in_lock:
            self.child.stdin.write(raw if raw.endswith(b"\n") else raw + b"\n")
            self.child.stdin.flush()

    def call(self, tool: str, arguments: dict[str, Any]) -> Any:
        with self.lock:
            self.seq += 1
            rid = f"kc-mail-{self.seq}"
            box: queue.Queue[dict[str, Any]] = queue.Queue()
            self.internal[rid] = box
        req: dict[str, Any] = {"jsonrpc": "2.0", "id": rid, "method": "tools/call"}
        req["params"] = {"name": tool, "arguments": arguments}
        self.to_child(json.dumps(req).encode())
        try:
            msg = box.get(timeout=120)
        finally:
            self.internal.pop(rid, None)
        if "error" in msg:
            raise RuntimeError(str(msg["error"].get("message") or msg["error"]))
        result = msg.get("result") or {}
        for block in result.get("content") or []:
            if isinstance(block, dict) and block.get("type") == "text":
                return json.loads(str(block.get("text") or "null"))
        return result.get("structuredContent")

    def answer_subject(self, rid: Any, args: dict[str, Any]) -> None:
        try:
            text = json.dumps(subject_search(self.call, args))
            result: dict[str, Any] = {"content": [{"type": "text", "text": text}]}
        except Exception as exc:  # noqa: BLE001 -- the error goes back to the caller
            result = {"content": [{"type": "text", "text": f"Error: {exc}"}], "isError": True}
        self.emit({"jsonrpc": "2.0", "id": rid, "result": result})

    def from_client(self, raw: bytes) -> None:
        try:
            msg = json.loads(raw)
        except ValueError:
            self.to_child(raw)
            return
        if isinstance(msg, dict) and "id" in msg:
            method = msg.get("method")
            raw_params = msg.get("params")
            params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}
            if method == "tools/list":
                self.listing.add(msg["id"])
            elif method == "tools/call":
                name = str(params.get("name") or "")
                if name == SUBJECT_TOOL:
                    args = params.get("arguments")
                    worker = threading.Thread(
                        target=self.answer_subject,
                        args=(msg["id"], args if isinstance(args, dict) else {}),
                        daemon=True,
                    )
                    self.workers.append(worker)
                    worker.start()
                    return
                if name in LISTING_TOOLS:
                    self.tracked[msg["id"]] = name
        self.to_child(raw)

    def from_child(self, raw: bytes) -> None:
        try:
            msg = json.loads(raw)
        except ValueError:
            return  # not a frame: never relay unread bytes to the model
        if not isinstance(msg, dict):
            return
        rid = msg.get("id")
        if isinstance(rid, str) and rid in self.internal:
            self.internal[rid].put(msg)
            return
        if rid in self.listing and "result" in msg:
            self.listing.discard(rid)
            result = dict(msg["result"] or {})
            result["tools"] = [*(result.get("tools") or []), SUBJECT_TOOL_SPEC]
            msg = {**msg, "result": result}
        elif rid in self.tracked:
            self.tracked.pop(rid, None)
            if "result" in msg:
                msg = {**msg, "result": project_result(msg["result"])}
        self.emit(msg)

    def pump_child(self) -> None:
        assert self.child.stdout is not None
        for line in self.child.stdout:
            if line.strip():
                self.from_child(line)


def main(argv: list[str]) -> int:
    """Relay stdin/stdout to the child named after ``--``; the child's exit code."""
    cmd = argv[argv.index("--") + 1 :] if "--" in argv else argv
    if not cmd:
        print("usage: python -m kiro_crew.swarm_mail_proxy -- <command> [args]", file=sys.stderr)
        return 2
    child = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    proxy = _Proxy(child, sys.stdout.buffer)
    threading.Thread(target=proxy.pump_child, daemon=True).start()
    try:
        for line in sys.stdin.buffer:
            if line.strip():
                proxy.from_client(line)
    finally:
        # The client hung up: answer the subject searches still running first.
        for worker in proxy.workers:
            worker.join(timeout=300)
        if child.stdin is not None:
            child.stdin.close()
    return child.wait()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
