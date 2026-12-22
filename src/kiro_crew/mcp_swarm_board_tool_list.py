"""The tool catalogue of the ``kirocrew-swarm-board`` MCP server (Swarm mode, RFC 5.1).

What ``tools/list`` returns and what ``initialize`` says about the server. The
handlers live in :mod:`kiro_crew.mcp_swarm_board`. The server is mounted only on the
facilitator and the two member specs; every verb is checked again in the gateway
against the board, so a caller that is not the run's facilitator or a member the
board names gets ``not_a_swarm``.
"""

from __future__ import annotations

import copy
from typing import Any

from kiro_crew.mcp_shared_listing import StdioServer

SERVER_NAME = "kirocrew-swarm-board"
SERVER_VERSION = "1.0.0"

FACILITATOR_TOOLS: tuple[str, ...] = (
    "swarm_start",
    "swarm_status",
    "swarm_stop",
    "swarm_request",
)
MEMBER_TOOLS: tuple[str, ...] = ("swarm_read", "swarm_post")
#: A Swarm mode poster worker's one board tool (served only on its spec).
POSTER_TOOLS: tuple[str, ...] = ("swarm_publish",)
SWARM_TOOLS: tuple[str, ...] = FACILITATOR_TOOLS + MEMBER_TOOLS + POSTER_TOOLS


def _id(what: str) -> dict[str, Any]:
    return {
        "type": "string",
        "pattern": "^[a-z0-9][a-z0-9-]{0,39}$",
        "maxLength": 40,
        "description": f"{what}: lower-case letters, digits and dashes, at most 40 characters.",
    }


_RUN_NUMBER: dict[str, Any] = {
    "type": "integer",
    "minimum": 1,
    "description": "The run number (the Swarm panel's Runs tab; swarm_status lists them).",
}
_RUN_ARG: dict[str, Any] = {
    "oneOf": [_RUN_NUMBER, {"type": "string", "enum": ["new"]}],
    "description": 'A run number to replace its brief before Start, or "new" for another run.',
}

_SECTION_ARGS: dict[str, Any] = {
    "section": {
        "type": "string",
        "enum": [
            "threads",
            "findings",
            "proposals",
            "checks",
            "asks",
            "notes",
            "cite_reads",
            "recruits",
            "refusals",
        ],
        "description": "Return only this board section (newer than since), fitted to one reply.",
    },
    "since": {
        "type": "integer",
        "minimum": 0,
        "description": "With section: only entries after this board seq.",
    },
}

_TOOLS: list[dict[str, Any]] = [
    {
        "name": "swarm_start",
        "description": (
            "Record the swarm brief as PROPOSED. Nothing runs until the person presses "
            "Start on the Swarm panel. A chat may run several swarms at once, up to its cap: "
            'run=N replaces run N\'s brief before its Start, run="new" opens another run, '
            "and with no run the newest brief waiting for Start is replaced (or a new run "
            "opens). The brief sets limits only, never roles, a plan or workstreams."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "run": _RUN_ARG,
                "objective": {"type": "string", "description": "The open objective."},
                "name": {
                    "type": "string",
                    "maxLength": 64,
                    "description": "A short slug naming the run, e.g. funnel-loss-week-51. A name any run on this host already has (live or ended) is refused (run_name_taken), so a reset cannot start the same work twice. Under YOLO or Trust all only a named run starts at once.",
                },
                "model": {
                    "type": "string",
                    "maxLength": 128,
                    "description": "The run's model id (members, recruits and the checker): only a model the person named in this chat (otherwise refused, model_not_named), never one from memory. Omit for the gateway default. Must be a model this login offers.",
                },
                "step": {
                    "type": "string",
                    "maxLength": 16,
                    "description": "On a goal with plan steps: the step this run is for. It settles when the run ends (accepted: done; otherwise partial).",
                },
                "reason": {
                    "type": "string",
                    "maxLength": 1000,
                    "description": "Why this model, size and budget for this run (one line). Kiro Crew writes it, with the run's limits, to the chat's notes/decisions.md.",
                },
                "member_models": {
                    "type": "array",
                    "maxItems": 60,
                    "items": {"type": "string", "maxLength": 128},
                    "description": "Optional mixed roster: member N runs on entry (N-1) mod length.",
                },
                "done_when": {"type": "string", "description": "What done means."},
                "style": {
                    "type": "string",
                    "enum": ["free", "research"],
                    "description": "free (default, self-organizing) or research (checked deliverable).",
                },
                "style_reason": {"type": "string", "description": "One line: why this style."},
                "members_at_start": {
                    "type": "integer",
                    "minimum": 2,
                    "maximum": 60,
                    "description": "Members opened at Start (default 3).",
                },
                "member_cap": {
                    "type": "integer",
                    "minimum": 2,
                    "maximum": 60,
                    "description": "Most members the run may plan (default 5); at most this host's agent.swarm_max_member_cap (up to 60).",
                },
                "time_limit_min": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 1440,
                    "description": "Minutes from Start (default 30).",
                },
                "budget_credits": {
                    "type": "number",
                    "description": "Best-effort credit budget: only a number the person gave in this chat (otherwise refused, budget_not_named). Omit it and Kiro Crew sets it from the formula members x credits per member-minute x minutes x 0.5 and shows the working in the brief.",
                },
                "block_aws": {
                    "type": "boolean",
                    "description": "Block AWS access for this run's members (default false: AWS is open through creds-agent and the profiles in ~/.aws/config, production profiles always denied). Only when the person asks.",
                },
                "inputs": {
                    "type": "array",
                    "maxItems": 20,
                    "items": {"type": "string", "maxLength": 400},
                    "description": "Absolute folders members may read (read-only) beyond their own and the run's folders: earlier runs' files, deliverables, data the objective names. Members cannot read other folders of this host's data home or home folder; a folder holding something hidden (sessions, other chats, credentials) is refused.",
                },
                "evidence": {
                    "type": "string",
                    "enum": ["none", "lines"],
                    "description": "lines when the goal asks for exact source lines: every proposal then cites {path, lines} and passes only once a member other than its author has read them (default none).",
                },
                "pre_approved_raise": {
                    "type": "number",
                    "minimum": 0,
                    "description": "Only when the person's goal pre-approves it: credits Kiro Crew may add once on a real budget hold, logged as the person's pre-approval (default 0, off).",
                },
                "memory": {
                    "type": "string",
                    "enum": ["none", "chat"],
                    "description": "none (default) or chat: members read this chat's memory.",
                },
                "tools": {
                    "type": "string",
                    "enum": ["read-only", "open"],
                    "description": "read-only (default) or open (file writes and commands under the person's approval rules).",
                },
                "servers": {
                    "type": "array",
                    "maxItems": 64,
                    "items": {"type": "string", "maxLength": 80},
                    "description": "With tools open: only these of the person's MCP servers (by mcp.json name) are mounted on members, plus the board. Omit for every server. A large run should name only what it needs: each member starts its own copy of each server.",
                },
                "quiet_secs": {
                    "type": "integer",
                    "minimum": 30,
                    "maximum": 3600,
                    "description": "Quiet period before a proposal with a third of its voters' endorsements passes (default 300).",
                },
                "max_checks": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 5,
                    "description": "Research mode: checker attempts (default 2).",
                },
                "check_limit_min": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 120,
                    "description": "Research mode: minutes per check (default 10).",
                },
            },
            "required": ["objective", "done_when"],
            "additionalProperties": False,
        },
    },
    {
        "name": "swarm_status",
        "description": (
            "Read the swarm board (state, members, proposals, checks, asks newest first, "
            "budget, deadline, and what changed since your last status read), always as "
            "one whole reply: older threads and findings are left out when it is long "
            "(trimmed says what), and section=... since=N reads one section. The board log "
            "file (board.log) holds every event. With note=..., first post the person's "
            "words as a note every member can read (as data). Names the chat's runs; run=N "
            "reads that run (default: the only live run, else the newest)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "run": _RUN_NUMBER,
                **_SECTION_ARGS,
                "note": {
                    "type": "string",
                    "maxLength": 4000,
                    "description": "The person's words to post as a note every member reads.",
                },
                "plan": {
                    "type": "string",
                    "maxLength": 8000,
                    "description": (
                        "The remaining steps of your plan, replacing notes/plan.md: Status "
                        "shows it, and every wake should continue from it."
                    ),
                },
                "cite_read": {
                    "type": "object",
                    "properties": {
                        "proposal": {"type": "string", "description": "The proposal id."},
                        "path": {"type": "string", "description": "The cited file."},
                        "lines": {"type": "string", "description": "The range you read."},
                    },
                    "required": ["proposal", "path", "lines"],
                    "description": "Record that you opened a proposal's cited lines yourself.",
                },
                "steps": {
                    "type": "array",
                    "maxItems": 30,
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {
                                "type": "string",
                                "maxLength": 16,
                                "description": "A short step id, e.g. S1.",
                            },
                            "title": {
                                "type": "string",
                                "maxLength": 200,
                                "description": "What the step does.",
                            },
                            "after": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "Earlier step ids it waits on.",
                            },
                            "fallback": {
                                "type": "string",
                                "maxLength": 600,
                                "description": "The goal's answer when its worker asks.",
                            },
                            "person": {
                                "type": "boolean",
                                "description": "The goal has the person approve this step's result (human_approval allowed).",
                            },
                        },
                        "required": ["id", "title"],
                    },
                    "description": (
                        "The goal's steps, in order, kept by Kiro Crew: id (S1...), title, "
                        "after (the step ids it waits on; omitted = the step before; [] = "
                        "independent), fallback (what the goal says to do when the step's "
                        "worker asks a question; Kiro Crew answers with it and the step "
                        "settles partial). A worker dispatch's title starts with its step id "
                        "('S2: ...'), a run names its step in swarm_start step=; a step "
                        "starts only once the steps it waits on settle (its item's "
                        "acceptance check), and the goal closes when the last step "
                        "settles. Work naming no step is outside the plan; [] clears it."
                    ),
                },
                "step": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string", "description": "The step id."},
                        "state": {
                            "type": "string",
                            "enum": ["running", "held", "done", "partial", "skipped", "failed"],
                            "description": "The step's new state.",
                        },
                        "note": {
                            "type": "string",
                            "maxLength": 300,
                            "description": "Why, one line.",
                        },
                    },
                    "required": ["id", "state"],
                    "description": (
                        "Move one plan step yourself: a step no worker or run settles (a "
                        "person task), or one to skip."
                    ),
                },
                "close_goal": {
                    "type": "string",
                    "maxLength": 480,
                    "description": (
                        "Close the goal, with the reason (the person's words): every open "
                        "worker item is closed abandoned and every open person request "
                        "closed, then Kiro Crew writes the final goal total."
                    ),
                },
                "orchestrator_model": {
                    "type": "string",
                    "maxLength": 120,
                    "description": (
                        "Set your own model for this goal (the chat's model, applied after "
                        "this turn; recorded in decisions.md). Workers you dispatch run on "
                        "the chat's model unless the dispatch names one."
                    ),
                },
                "decision": {
                    "type": "string",
                    "maxLength": 2000,
                    "description": (
                        "One line for the chat's notes/decisions.md (dated by Kiro Crew): "
                        "what you decided, why, and the run or work item it concerns."
                    ),
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "swarm_stop",
        "description": (
            "End one swarm run now (run=N; may be left out when only one run is live). "
            "Cannot be undone; that run's members are closed. Workers and other runs go on."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "run": _RUN_NUMBER,
                "reason": {"type": "string", "maxLength": 480, "description": "Why the run stops."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "swarm_request",
        "description": (
            "Record what the goal waits on from a person, or close it. action=open with "
            "what, owner, due and unblocks (the answer that unblocks it) writes a request "
            "(id R-NNN) to notes/requests.md and lists it on the Swarm panel's Status; the "
            "person answers there, which closes it and wakes you. action=answer with id and "
            "answer closes one the person answered in this chat, in their words."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["open", "answer"]},
                "what": {"type": "string", "maxLength": 1000, "description": "What is asked."},
                "owner": {"type": "string", "maxLength": 120, "description": "Who answers it."},
                "due": {"type": "string", "maxLength": 60, "description": "When it is due."},
                "unblocks": {
                    "type": "string",
                    "maxLength": 600,
                    "description": "The answer that unblocks the goal.",
                },
                "id": {"type": "string", "maxLength": 12, "description": "R-NNN (action=answer)."},
                "answer": {
                    "type": "string",
                    "maxLength": 2000,
                    "description": "The person's answer, in their words (action=answer).",
                },
                "source": {
                    "type": "string",
                    "enum": ["chat", "status"],
                    "description": "Where the person answered (action=answer; default chat).",
                },
                "duplicate_of": {
                    "type": "string",
                    "maxLength": 12,
                    "description": "R-NNN this request repeats; it closes as its duplicate (action=answer).",
                },
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    },
    {
        "name": "swarm_publish",
        "description": (
            "A Swarm mode poster's one post: destination (slack:<channel id> the person "
            "listed in notes/destinations.md), key (a dedupe key; one post per key), text, "
            "and thread for a reply. Refused for a destination not listed or a key already "
            "posted. In dry run the post is written to notes/posts.md and nothing is sent; "
            "otherwise the Slack post tool may then send exactly this post once."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "destination": {"type": "string", "maxLength": 60},
                "key": {"type": "string", "maxLength": 80},
                "text": {"type": "string", "maxLength": 4000},
                "thread": {"type": "string", "maxLength": 40},
            },
            "required": ["destination", "key", "text"],
            "additionalProperties": False,
        },
    },
    {
        "name": "swarm_read",
        "description": (
            "Read the run state and what changed for you since your last read, with the "
            "paths of the board log (every event, one per line) and state file. "
            "section=... since=N returns one board section instead. The first call joins "
            "you to the swarm and must carry name: the name you chose, which the others "
            "see. Names are 2-20 characters (lower-case letters, digits, single dashes, a "
            "letter first), unique in the run; a refused name asks again."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "maxLength": 20,
                    "description": "Your chosen name; needed on the first call only.",
                },
                **_SECTION_ARGS,
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "swarm_post",
        "description": (
            "Write to the swarm board. kind: post (thread, text, title?, cites?), finding "
            "(finding, text, sources?), propose (text, cites, answers?), endorse/challenge/"
            "withdraw (proposal, text?), recruit (text), ask (text: a question for the "
            "person), check (research-mode checker only: result pass|fail, text), "
            "cite_read (proposal, path, lines: you opened those cited lines). A propose "
            "carries citations [{path, lines}] when the brief requires source lines."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {
                    "type": "string",
                    "description": "What this write is; see the tool description for each kind's fields.",
                    "enum": [
                        "post",
                        "finding",
                        "propose",
                        "endorse",
                        "challenge",
                        "withdraw",
                        "recruit",
                        "ask",
                        "check",
                        "cite_read",
                    ],
                },
                "thread": _id("The thread id (kind=post)"),
                "title": {
                    "type": "string",
                    "maxLength": 120,
                    "description": "A thread title (kind=post).",
                },
                "text": {"type": "string", "maxLength": 4000, "description": "The write's text."},
                "finding": _id("The finding id; the same id again is a new version (kind=finding)"),
                "sources": {
                    "type": "array",
                    "items": {"type": "string", "maxLength": 512, "description": "One source."},
                    "maxItems": 10,
                    "description": "Where the finding comes from (kind=finding).",
                },
                "cites": {
                    "type": "object",
                    "description": "The exact finding versions this rests on: {finding id: version}.",
                    "additionalProperties": {"type": "integer", "minimum": 1},
                },
                "proposal": _id("The proposal answered (endorse, challenge, withdraw, cite_read)"),
                "citations": {
                    "type": "array",
                    "maxItems": 20,
                    "items": {
                        "type": "object",
                        "properties": {
                            "path": {
                                "type": "string",
                                "maxLength": 400,
                                "description": "The file.",
                            },
                            "lines": {
                                "type": "string",
                                "maxLength": 40,
                                "description": "e.g. 12-40.",
                            },
                        },
                        "required": ["path", "lines"],
                    },
                    "description": "Source lines a proposal rests on (kind=propose).",
                },
                "path": {
                    "type": "string",
                    "maxLength": 400,
                    "description": "The cited file you read (kind=cite_read).",
                },
                "lines": {
                    "type": "string",
                    "maxLength": 40,
                    "description": "The line range you read, e.g. 12-40 (kind=cite_read).",
                },
                "answers": _id(
                    "The challenged proposal this new proposal replies to (kind=propose)"
                ),
                "result": {
                    "type": "string",
                    "enum": ["pass", "fail"],
                    "description": "The check's result (kind=check, research-mode checker only).",
                },
            },
            "required": ["kind"],
            "additionalProperties": False,
        },
    },
]


def _list_tools() -> list[dict[str, Any]]:
    """Every swarm verb; the gateway decides who may call which."""
    return copy.deepcopy(_TOOLS)


def _redeem_pickup() -> None:
    """Redeem an enforced harness's one-time pickup, as ``kirocrew-work`` does."""
    from kiro_crew.agent_ipc_client import redeem_server_pickup

    redeem_server_pickup()


SERVER = StdioServer(
    name=SERVER_NAME,
    version=SERVER_VERSION,
    list_tools=_list_tools,
    advertise_caller_identity=True,
    before_first_request=_redeem_pickup,
)
