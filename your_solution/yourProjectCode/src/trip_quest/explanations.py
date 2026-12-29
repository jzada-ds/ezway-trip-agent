"""Takes the free text out of an answer, one numbered sentence at a time, so no sentence can be passed over."""

from __future__ import annotations

import re
from typing import Any, NamedTuple

from trip_quest.analysis import read_plan

_CODE = re.compile(r"^```.*?^```[ \t]*$", re.S | re.M)
_HEADING = re.compile(r"^#+\s")
_BULLET = re.compile(r"^(?:[-*•]|\d+[.)])\s+")
_END = re.compile(r"(?<=[.!?])\s+")


class Sentence(NamedTuple):
    n: int
    place: str
    text: str


def sentences(text: str) -> list[str]:
    found = []
    for line in _CODE.sub("", text.replace("\r\n", "\n")).splitlines():
        line = line.strip().replace("**", "").replace("`", "")
        if not line or _HEADING.match(line) or set(line) <= set("-|: "):
            continue
        found += [s for s in _END.split(_BULLET.sub("", line)) if s]
    return found


def tradeoff_texts(plan: dict[str, Any], name: str) -> list[tuple[str, str]]:
    fields = (("issue", "הנושא"), ("decision", "ההחלטה"), ("reason", "הסיבה"))
    return [
        (f"{name}, פשרה {n}, {label}", str(tradeoff[key]))
        for n, tradeoff in enumerate(plan.get("tradeoffs") or [], 1)
        for key, label in fields
        if tradeoff.get(key)
    ]


def number(parts: list[tuple[str, str]]) -> list[Sentence]:
    split = [(place, sentence) for place, text in parts for sentence in sentences(text)]
    return [Sentence(n, place, text) for n, (place, text) in enumerate(split, 1)]


def free_text(answer: str) -> list[Sentence]:
    """Everything a single-agent answer says in words: the explanation, the tradeoffs and the question."""
    plan = read_plan(answer) or {}
    parts = [("הסבר", answer)]
    parts += [("אילוץ שלא מתקיים", str(v)) for v in plan.get("violated_constraints") or []]
    if question := plan.get("question_for_human"):
        parts.append(("שאלה לנועה", str(question)))
    plans = plan.get("alternatives") or [plan]
    for n, each in enumerate(plans, 1):
        parts += tradeoff_texts(each, f"תוכנית P{n}")
    return number(parts)
