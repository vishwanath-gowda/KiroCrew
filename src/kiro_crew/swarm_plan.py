"""A Swarm mode goal's plan steps: order, dependencies, fallbacks (e2e v7, GPT M2).

The orchestrator declares the goal's steps once (``swarm_status steps=[...]``); they
live in the chat's ``notes/plan.json`` beside ``plan.md``. Each step waits on the
steps it names in ``after`` (by default the step before it, so a plan runs in its
declared order; ``after: []`` marks a step independent). Kiro Crew binds a step to
the worker item whose title starts with the step's id, or to the run started with
``step=``, and moves the step as they report:

- a worker ``question`` on a step with a ``fallback`` is answered with the fallback
  (the step is then ``partial``); without one the step is ``held``;
- a held step holds only the steps that wait on it;
- a step settles ``done``, ``partial`` or ``skipped``; the goal closes when its last
  step settles.

Pure functions over plain dicts plus the file read and write; the runtime and the
routes hold the lock.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Final

PLAN_JSON: Final[str] = "plan.json"
WAITING: Final[str] = "waiting"
RUNNING: Final[str] = "running"
HELD: Final[str] = "held"
DONE: Final[str] = "done"
PARTIAL: Final[str] = "partial"
SKIPPED: Final[str] = "skipped"
#: The step's item failed its acceptance check (internal 9a118d6).
FAILED: Final[str] = "failed"
SETTLED: Final[frozenset[str]] = frozenset({DONE, PARTIAL, SKIPPED, FAILED})
STATES: Final[frozenset[str]] = frozenset({WAITING, RUNNING, HELD, DONE, PARTIAL, SKIPPED, FAILED})
MAX_STEPS: Final[int] = 30
_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,15}$")


class PlanError(ValueError):
    """A plan or step update Kiro Crew refuses; the message says why."""


def _text(value: Any, cap: int) -> str:
    return " ".join(str(value or "").split())[:cap]


def parse_steps(raw: Any) -> list[dict[str, Any]]:
    """Validate the orchestrator's steps; each in declared order, ``waiting``. An empty
    list clears the goal's plan."""
    if not isinstance(raw, list):
        raise PlanError("steps must be a list of {id, title, after?, fallback?} ([] clears)")
    if len(raw) > MAX_STEPS:
        raise PlanError(f"a plan has at most {MAX_STEPS} steps")
    steps: list[dict[str, Any]] = []
    seen: list[str] = []
    for i, entry in enumerate(raw):
        if not isinstance(entry, dict):
            raise PlanError(f"step {i + 1} must be an object")
        sid = str(entry.get("id") or "").strip()
        if not _ID_RE.match(sid):
            raise PlanError(f"step {i + 1}: id must be a short name like S1")
        if sid in seen:
            raise PlanError(f"step id {sid} is used twice")
        title = _text(entry.get("title"), 200)
        if not title:
            raise PlanError(f"step {sid}: title must be a non-empty string")
        after_raw = entry.get("after")
        if after_raw is None:
            after = seen[-1:]
        elif isinstance(after_raw, list):
            after = [str(a).strip() for a in after_raw]
        else:
            raise PlanError(f"step {sid}: after must be a list of earlier step ids")
        for dep in after:
            if dep not in seen:
                raise PlanError(f"step {sid}: after names {dep!r}, which is not an earlier step")
        steps.append(
            {
                "id": sid,
                "title": title,
                "after": after,
                "fallback": _text(entry.get("fallback"), 600),
                # A step whose result the person approves (human_approval): only such
                # a step may gate on the person (internal e2e v9, GPT M5).
                "person": entry.get("person") is True,
                "state": WAITING,
                "item": "",
                "run": None,
                "held_by": "",
                "partial": False,
                "note": "",
            }
        )
        seen.append(sid)
    return steps


def keep_fallbacks(plan: dict[str, Any], before: dict[str, Any]) -> list[str]:
    """Give each step of *plan* with no fallback the fallback its namesake in *before*
    had (a replaced or restored plan, e2e v8 GPT M2). The step ids that kept one."""
    kept: list[str] = []
    for step in plan.get("steps") or []:
        if step.get("fallback"):
            continue
        old = by_id(before, str(step.get("id") or "")) if before else None
        if old is not None and old.get("fallback"):
            step["fallback"] = old["fallback"]
            kept.append(str(step["id"]))
    return kept


def read(notes: Path) -> dict[str, Any]:
    """The chat's plan, ``{}`` when it has no steps."""
    try:
        data = json.loads((notes / PLAN_JSON).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    ok = isinstance(data, dict) and isinstance(data.get("steps"), list) and data["steps"]
    return data if ok else {}


def archive(notes: Path, into: Path) -> Path | None:
    """Move the plan of a goal that has closed into *into* (its run's notes folder),
    so the next goal starts with none (internal 9a118d6). The new path, or ``None``."""
    src = notes / PLAN_JSON
    if not src.exists():
        return None
    into.mkdir(parents=True, exist_ok=True)
    dest = into / PLAN_JSON
    n = 1
    while dest.exists():
        n += 1
        dest = into / f"plan-{n}.json"
    os.replace(src, dest)
    return dest


def write(notes: Path, plan: dict[str, Any]) -> None:
    """Replace ``notes/plan.json`` (atomic)."""
    notes.mkdir(parents=True, exist_ok=True)
    tmp = notes / f".{PLAN_JSON}.tmp"
    tmp.write_text(json.dumps(plan, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, notes / PLAN_JSON)


def by_id(plan: dict[str, Any], sid: str) -> dict[str, Any] | None:
    return next((s for s in plan.get("steps") or [] if s.get("id") == sid), None)


def step_of_title(plan: dict[str, Any], title: str) -> dict[str, Any] | None:
    """The step a dispatch title names: it starts with the step's id and ``:``, a space
    or ``-`` (``S2: post the summary``)."""
    head = str(title or "").strip()
    for step in plan.get("steps") or []:
        sid = str(step.get("id") or "")
        if head == sid or (
            head.startswith(sid) and head[len(sid) : len(sid) + 1] in (":", " ", "-")
        ):
            return step
    return None


def open_deps(plan: dict[str, Any], step: dict[str, Any]) -> list[dict[str, Any]]:
    """The steps *step* still waits on (named in its ``after`` and not settled)."""
    return [
        d
        for d in (by_id(plan, a) for a in step.get("after") or [])
        if d is not None and d.get("state") not in SETTLED
    ]


def ready(plan: dict[str, Any]) -> list[dict[str, Any]]:
    """Waiting steps whose dependencies have all settled, in declared order."""
    return [
        s for s in plan.get("steps") or [] if s.get("state") == WAITING and not open_deps(plan, s)
    ]


def all_settled(plan: dict[str, Any]) -> bool:
    steps = plan.get("steps") or []
    return bool(steps) and all(s.get("state") in SETTLED for s in steps)


def wait_text(plan: dict[str, Any], step: dict[str, Any]) -> str:
    """Why *step* cannot start now, ``""`` when it can."""
    if step.get("state") != WAITING:
        return f"step {step['id']} is already {step.get('state')}"
    deps = open_deps(plan, step)
    if not deps:
        return ""
    return f"step {step['id']} waits on " + ", ".join(
        f"{d['id']} ({d.get('state')}"
        + (f": {d['held_by']}" if d.get("state") == HELD and d.get("held_by") else "")
        + ")"
        for d in deps
    )


def ready_text(plan: dict[str, Any]) -> str:
    """The next steps for a wake: what is ready, in order, or what holds the rest."""
    if all_settled(plan):
        return "every plan step has settled"
    now = ready(plan)
    if now:
        return "ready now, in order: " + "; ".join(
            f"{s['id']} ({s['title']}): dispatch it with a title that starts '{s['id']}:'"
            for s in now
        )
    held = [s for s in plan.get("steps") or [] if s.get("state") == HELD]
    running = [s["id"] for s in plan.get("steps") or [] if s.get("state") == RUNNING]
    parts = []
    if running:
        parts.append("running: " + ", ".join(running))
    if held:
        parts.append("held: " + "; ".join(f"{s['id']} ({s.get('held_by')})" for s in held))
    return "nothing is ready yet; " + ("; ".join(parts) or "every open step waits")


def settle(step: dict[str, Any], *, partial: bool = False, note: str = "") -> None:
    """Mark *step* settled: ``partial`` when a fallback answered it or *partial*."""
    step["state"] = PARTIAL if (partial or step.get("partial")) else DONE
    step["held_by"] = ""
    if note:
        step["note"] = _text(note, 300)


def hold(step: dict[str, Any], why: str) -> None:
    step["state"] = HELD
    step["held_by"] = _text(why, 300)


def update(plan: dict[str, Any], raw: Any) -> dict[str, Any]:
    """The orchestrator's own step update (``{id, state, note?}``): for a step no item
    or run settles, such as a person task, or to skip one. The updated step."""
    if not isinstance(raw, dict):
        raise PlanError("step must be an object {id, state, note?}")
    step = by_id(plan, str(raw.get("id") or ""))
    if step is None:
        raise PlanError(f"no plan step {raw.get('id')!r}")
    state = str(raw.get("state") or "")
    if state not in STATES:
        raise PlanError(f"state must be one of {sorted(STATES)}")
    if state in (RUNNING, DONE, PARTIAL) and step.get("state") == WAITING:
        why = wait_text(plan, step)
        if why:
            raise PlanError(why)
    note = _text(raw.get("note"), 300)
    if state in (DONE, PARTIAL):
        settle(step, partial=state == PARTIAL, note=note)
    elif state == HELD:
        hold(step, note or "held by the orchestrator")
    else:
        step["state"] = state
        step["held_by"] = ""
        if note:
            step["note"] = note
    return step
