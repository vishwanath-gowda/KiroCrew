"""Where a swarm run's model and budget come from (owner ruling R1).

A run's model is the one the person named, else the gateway default; its budget is
the number the person gave, else Kiro Crew's formula. Saved memory never picks
either: the orchestrator reads memory, so a value it passes to ``swarm_start`` is
admitted only when the person's own messages in the chat name it
(:func:`person_texts`: rows the person typed, never an injected context block, a
wake, a cron or a ``session_send``). The check runs at brief admission, so an
auto-started run (YOLO, Trust all) passes it too.

The formula (:func:`formula_budget`): for each member at start, its model's credits
per active member-turn-minute, times the time limit, times
:data:`BUDGET_OCCUPANCY`. A model's rate is learned from this gateway's settled
member turns of that model (``swarm_runtime.model_rate``, credits per second of a
running member turn; the orchestrator's turns never count); before any has settled
it is :data:`MEMBER_MINUTE_PRIOR`.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable
from typing import Any, Final

#: Credits per active member-turn-minute before a model's member turns have settled
#: on this gateway (measured on the swarm host, 2026-12-21; Sonnet's on few turns).
MEMBER_MINUTE_PRIOR: Final[tuple[tuple[str, float], ...]] = (
    ("haiku", 0.5),
    ("sonnet", 0.4),
    ("opus", 2.1),
)
#: The share of a run's minutes a member is taken to spend in a turn (owner ruling).
BUDGET_OCCUPANCY: Final[float] = 0.5
#: Formula budgets are rounded up to a multiple of this many credits.
BUDGET_ROUND: Final[float] = 10.0
#: Words a model id shares with others of its vendor: they name no model alone.
_VENDOR_WORDS: Final[frozenset[str]] = frozenset(
    {"claude", "gpt", "anthropic", "openai", "model", "latest", "preview", "chat", "us", "v"}
)
_NUMBER_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?\s*([kK])?(?![\w])"
)


def person_texts(messages: Iterable[dict[str, Any]], human_key: str) -> list[str]:
    """The text of every user row a person typed (``meta[human_key] is True``).

    A steer the person took back keeps the flag with its text cleared, so it adds
    nothing (``history_schema.is_retracted_steer_row``)."""
    out: list[str] = []
    for m in messages:
        if not isinstance(m, dict) or m.get("role") != "user":
            continue
        meta = m.get("meta")
        if not (isinstance(meta, dict) and meta.get(human_key) is True):
            continue
        content = m.get("content")
        if isinstance(content, str):
            out.append(content)
        elif isinstance(content, list):
            out.extend(
                str(b.get("text") or "") for b in content if isinstance(b, dict) and b.get("text")
            )
    return out


def _words(text: str) -> str:
    return " " + " ".join(re.split(r"[^a-z0-9]+", text.lower())) + " "


def model_words(model: str) -> list[str]:
    """The words of *model* that name it: its family (``opus``) or its whole id."""
    parts = [p for p in re.split(r"[^a-z0-9]+", model.lower()) if p]
    family = [p for p in parts if p.isalpha() and len(p) >= 3 and p not in _VENDOR_WORDS]
    return family


def named_by_person(model: str, texts: list[str]) -> bool:
    """True when the person's messages name *model*: its whole id (any punctuation),
    or one of its family words (``opus`` for ``claude-opus-5.5``)."""
    if not model:
        return True
    whole = _words(model).strip()
    for text in texts:
        said = _words(text)
        if whole and f" {whole} " in said:
            return True
        if any(f" {w} " in said for w in model_words(model)):
            return True
    return False


def numbers_in(text: str) -> set[float]:
    """Every number written in *text*: ``20000``, ``20,000``, ``20k``, ``1.5k``, ``7.5``."""
    out: set[float] = set()
    for whole, frac, k in _NUMBER_RE.findall(text):
        try:
            value = float(whole.replace(",", "") + (f".{frac}" if frac else ""))
        except ValueError:
            continue
        out.add(value * 1000 if k else value)
    return out


def budget_named_by_person(budget: float, texts: list[str]) -> bool:
    """True when the person's messages give *budget* as a number."""
    return any(abs(n - budget) < 0.005 for t in texts for n in numbers_in(t))


def prior_rate(model: str) -> float | None:
    """:data:`MEMBER_MINUTE_PRIOR` for *model*, matched by substring; ``None`` if none."""
    low = model.lower()
    for needle, rate in MEMBER_MINUTE_PRIOR:
        if needle in low:
            return rate
    return None


def formula_budget(
    models: list[str],
    minutes: int,
    rate: Callable[[str], tuple[float, str]],
    floor: float = 0.0,
) -> tuple[float, str]:
    """``(budget, working)``: the members' models (one entry per member at start),
    each at ``rate(model)`` credits per active member-turn-minute, times *minutes*,
    times :data:`BUDGET_OCCUPANCY`, rounded up; at least *floor*.

    *rate* answers ``(credits per member-minute, where it came from)``. A mixed roster
    is summed member by member.
    """
    counts: dict[str, int] = {}
    for m in models:
        counts[m] = counts.get(m, 0) + 1
    total = 0.0
    parts: list[str] = []
    for model, n in counts.items():
        r, source = rate(model)
        total += n * r
        parts.append(f"{n} x {model or 'default model'} at {r:.3g}/member-min ({source})")
    raw = total * minutes * BUDGET_OCCUPANCY
    budget = max(BUDGET_ROUND, math.ceil(raw / BUDGET_ROUND) * BUDGET_ROUND)
    working = f"{' + '.join(parts)} x {minutes} min x {BUDGET_OCCUPANCY:g} = {raw:.1f}"
    if budget != raw:
        working += f", rounded up to {budget:g}"
    if floor and budget < floor:
        budget = math.ceil(floor / BUDGET_ROUND) * BUDGET_ROUND
        working += f"; raised to {budget:g}, the smallest budget the start floor admits"
    return float(budget), working
