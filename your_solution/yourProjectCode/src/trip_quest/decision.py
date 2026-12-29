"""What happens after the organizer answers.

She can pick an alternative by its number, or answer in her own words. Her words become changes from a closed list, she
sees them in words that code wrote, and only then is anything planned. Every plan is checked again from the start, with
only what she gave up released.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date as Date
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic_ai import Agent, ModelRetry, NativeOutput, RunContext
from pydantic_ai.models import Model

from trip_quest.agent_runs import run_agent
from trip_quest.analysis import check as official_check
from trip_quest.models import Scenario, TripPlan
from trip_quest.orchestrator import Team
from trip_quest.rules import check, destination_violations, money
from trip_quest.stage3 import settings_for
from trip_quest.world import World, scenario_from

PROMPT = Path(__file__).parent / "prompts" / "answer.md"
RENEWED_FOR_YEARS = 5
"""Assumed for a renewed passport. The plan still says until when it has to be valid, and she has to see to it."""
_NEEDS = {
    "group_budget": ("amount",),
    "personal_budget": ("traveler_id", "amount"),
    "passport_renewed": ("traveler_id",),
    "leave_out": ("traveler_id",),
    "dates": ("start_date", "end_date"),
}


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["group_budget", "personal_budget", "allow_israel", "passport_renewed", "leave_out", "dates"]
    traveler_id: str | None = None
    amount: int | None = None
    start_date: Date | None = None
    end_date: Date | None = None

    @model_validator(mode="after")
    def _complete(self) -> Change:
        if missing := [name for name in _NEEDS.get(self.kind, ()) if getattr(self, name) is None]:
            raise ValueError(f"{self.kind} needs {' and '.join(missing)}")
        if self.kind == "dates" and self.end_date <= self.start_date:
            raise ValueError("the trip has to end after it starts")
        return self


class Reading(BaseModel):
    changes: list[Change] = Field(default_factory=list)
    not_covered: str = ""


def _person(raw: dict[str, Any], traveler_id: str) -> dict[str, Any]:
    return next(t for t in raw["travelers"] if t["id"] == traveler_id)


def apply_changes(raw: dict[str, Any], changes: Sequence[Change]) -> dict[str, Any]:
    """A new scenario. The file she started from is never changed."""
    raw = copy.deepcopy(raw)
    for c in changes:
        if c.kind == "group_budget":
            raw["group_budget_ils"] = c.amount
        elif c.kind == "personal_budget":
            _person(raw, c.traveler_id)["personal_budget_ils"] = c.amount
        elif c.kind == "allow_israel":
            raw["abroad_only"] = False
        elif c.kind == "leave_out":
            raw["travelers"] = [t for t in raw["travelers"] if t["id"] != c.traveler_id]
        elif c.kind == "dates":
            raw["trip"] |= {"start_date": str(c.start_date), "end_date": str(c.end_date)}
            raw["trip"]["note"] = f"{(c.end_date - c.start_date).days + 1} ימים."
    for c in changes:  # last, because it depends on the dates
        if c.kind == "passport_renewed" and any(t["id"] == c.traveler_id for t in raw["travelers"]):
            end = Date.fromisoformat(raw["trip"]["end_date"])
            _person(raw, c.traveler_id)["passport_expires"] = str(end.replace(year=end.year + RENEWED_FOR_YEARS, day=1))
    return raw


def describe(changes: Sequence[Change], raw: dict[str, Any]) -> list[str]:
    """What she is asked to confirm."""
    lines = []
    for c in changes:
        name = _person(raw, c.traveler_id)["name"] if c.traveler_id else ""
        if c.kind == "group_budget":
            lines.append(f"תקציב הקבוצה משתנה מ-{money(raw['group_budget_ils'])} ל-{money(c.amount)}")
        elif c.kind == "personal_budget":
            before = _person(raw, c.traveler_id)["personal_budget_ils"]
            was = money(before) if before is not None else "ללא תקרה"
            lines.append(f"התקרה האישית של {name} משתנה מ-{was} ל-{money(c.amount)}")
        elif c.kind == "allow_israel":
            lines.append('מוותרים על הדרישה לחו"ל, ואפשר לטייל גם בארץ')
        elif c.kind == "passport_renewed":
            lines.append(f"הדרכון של {name} יחודש לפני היציאה")
        elif c.kind == "leave_out":
            lines.append(f"{name} לא בין הנוסעים")
        else:
            trip = raw["trip"]
            lines.append(f"התאריכים משתנים מ-{trip['start_date']} עד {trip['end_date']} ל-{c.start_date} עד {c.end_date}")
    return lines


def kept(changes: Sequence[Change], raw: dict[str, Any]) -> list[str]:
    """What stays required. A request to keep something is not a change, and she has to see that it was not lost."""
    kinds = {c.kind for c in changes}
    gone = {c.traveler_id for c in changes if c.kind == "leave_out"}
    new_cap = {c.traveler_id for c in changes if c.kind == "personal_budget"}
    trip, lines = raw["trip"], []
    if not gone:
        lines.append("כולם נוסעים")
    if raw["abroad_only"] and "allow_israel" not in kinds:
        lines.append('היעד בחו"ל')
    if "group_budget" not in kinds:
        lines.append(f"תקציב הקבוצה: {money(raw['group_budget_ils'])}")
    lines.append("אף אחד אחר לא מחדש דרכון" if "passport_renewed" in kinds else "אף אחד לא מחדש דרכון")
    for t in raw["travelers"]:
        if t["personal_budget_ils"] is not None and t["id"] not in gone | new_cap:
            lines.append(f"התקרה האישית של {t['name']}: {money(t['personal_budget_ils'])}")
    if "dates" not in kinds:
        lines.append(f"התאריכים: {trip['start_date']} עד {trip['end_date']}")
    return lines


def _conditions(plan: TripPlan, changes: Sequence[Change], raw: dict[str, Any], world: World) -> list[str]:
    """What still has to happen in the real world. Measured against the passports as they are today."""
    today = {t["id"]: t["passport_expires"] for t in raw["travelers"]}
    after = apply_changes(raw, changes)
    for t in after["travelers"]:
        t["passport_expires"] = today[t["id"]]
    found = destination_violations(plan.destination, plan.traveler_ids, scenario_from(after), world)
    return [f"לפני שמזמינים צריך לחדש דרכון. {v.message}" for v in found if v.code == "passport"]


@dataclass(frozen=True)
class Decision:
    status: str
    """feasible, infeasible (with a new question), unresolved, or refused: the plan she chose breaks something else."""
    changes: list[Change]
    raw: dict[str, Any]
    """The scenario after her decision."""
    plan: dict[str, Any] | None
    conditions: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    def save(self, folder: Path, *, answer: str, question: dict[str, Any], **facts: Any) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        record = {
            "question": question["question"],
            "question_sha256": hashlib.sha256(json.dumps(question, ensure_ascii=False).encode()).hexdigest(),
            "answer": answer,
            "changes": [c.model_dump(mode="json", exclude_none=True) for c in self.changes],
            "status": self.status,
            "conditions": self.conditions,
            "problems": self.problems,
            **facts,
        }
        _write(folder / "decision.json", record)
        _write(folder / "scenario.json", self.raw)
        if self.plan is not None and not (folder / "trip_plan.json").exists():
            _write(folder / "trip_plan.json", self.plan)
        return folder


def _write(path: Path, value: Any) -> None:
    with path.open("x", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


# --- by number -------------------------------------------------------------------------------------------------------


def _changes_of(alternative: dict[str, Any], raw: dict[str, Any], world: World) -> list[Change]:
    """What choosing this alternative means, no more than it declared."""
    plan, scenario = TripPlan.model_validate(alternative["plan"]), scenario_from(raw)
    if alternative["relaxes"] == "abroad_only":
        return [Change(kind="allow_israel")]
    if alternative["relaxes"] == "everyone_travels":
        return [Change(kind="leave_out", traveler_id=t.id) for t in scenario.travelers if t.id not in plan.traveler_ids]
    if alternative["relaxes"] == "passport":
        blocked = destination_violations(plan.destination, plan.traveler_ids, scenario, world)
        people = [t for v in blocked if v.code == "passport" for t in v.traveler_ids]
        return [Change(kind="passport_renewed", traveler_id=t) for t in people]
    cost = check(plan, scenario, world).cost
    over = [t for t in scenario.travelers if t.personal_budget_ils is not None and cost.per_traveler[t.id] > t.personal_budget_ils]
    more = [Change(kind="personal_budget", traveler_id=t.id, amount=-(-cost.per_traveler[t.id] // 1)) for t in over]
    return [Change(kind="group_budget", amount=cost.total), *more]


def choose(question: dict[str, Any], n: int, raw: dict[str, Any], world: World) -> Decision:
    offered = {a["n"]: a for a in question["alternatives"]}
    if n not in offered:
        raise ValueError(f"אין חלופה {n}. החלופות: {', '.join(map(str, offered))}")
    changes = _changes_of(offered[n], raw, world)
    after = apply_changes(raw, changes)
    plan = {"scenario_id": raw["scenario_id"], "status": "feasible"}
    plan |= {k: v for k, v in offered[n]["plan"].items() if k != "relaxes"}
    typed = TripPlan.model_validate(plan)
    problems = [v.message for v in check(typed, scenario_from(after), world).hard]
    problems += [f for f in official_check(plan, after)[0] if f not in problems]
    if problems:
        return Decision("refused", changes, after, None, problems=problems)
    return Decision("feasible", changes, after, plan, _conditions(typed, changes, raw, world))


# --- in her own words ------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class AnswerTask:
    text: str
    question: dict[str, Any]
    raw: dict[str, Any]

    def amounts(self) -> set[int]:
        """What an amount can be: a number she wrote, that much more or less than today, or the price of an offer."""
        said = {int(x.replace(",", "")) for x in re.findall(r"\d[\d,]*", self.text)}
        said |= {n * 1000 for n in said if n < 1000}
        today = {self.raw["group_budget_ils"], *(t["personal_budget_ils"] or 0 for t in self.raw["travelers"])}
        offers = {int(a["plan"]["budget"]["total"]) for a in self.question["alternatives"]}
        return said | offers | {t + n for t in today for n in said} | {t - n for t in today for n in said}


def answer_input(task: AnswerTask) -> str:
    raw, trip = task.raw, task.raw["trip"]
    people = "\n".join(
        f"[{t['id']}] {t['name']}. תקרה אישית: {money(t['personal_budget_ils']) if t['personal_budget_ils'] else 'אין'}"
        for t in raw["travelers"]
    )
    offers = "\n".join(
        f"{a['n']}. {a['name']}, {money(a['plan']['budget']['total'])}" for a in task.question["alternatives"]
    )
    return (
        f"# המצב היום\n\nתקציב הקבוצה: {money(raw['group_budget_ils'])}\nחו\"ל בלבד: {'כן' if raw['abroad_only'] else 'לא'}\n"
        f"תאריכים: {trip['start_date']} עד {trip['end_date']}\n{people}\n\n# החלופות שהוצעו לה\n\n{offers}\n\n"
        f"# השאלה ששאלת\n\n{task.question['question']}\n\n# התשובה שלה\n\n{task.text}"
    )


def answer_agent() -> Agent[AnswerTask, Reading]:
    agent = Agent(
        output_type=NativeOutput(Reading), instructions=PROMPT.read_text("utf-8"), deps_type=AnswerTask, retries=2
    )

    @agent.output_validator
    def is_what_she_said(ctx: RunContext[AnswerTask], reading: Reading) -> Reading:
        known, amounts = [t["id"] for t in ctx.deps.raw["travelers"]], ctx.deps.amounts()
        for c in reading.changes:
            if c.traveler_id and c.traveler_id not in known:
                raise ModelRetry(f"אין מטייל {c.traveler_id}. המטיילים: {', '.join(known)}")
            if c.amount is not None and c.amount not in amounts:
                raise ModelRetry(f"הסכום {c.amount:,} לא מופיע בתשובה שלה ולא נגזר ממנה")
        if not reading.changes and not reading.not_covered.strip():
            raise ModelRetry("אין שינוי ואין הסבר. כתוב ב-not_covered מה לא ברור")
        return reading

    return agent


async def read_answer(
    text: str,
    question: dict[str, Any],
    raw: dict[str, Any],
    folder: Path,
    connect: Callable[[str, str], Model],
    *,
    facts: dict[str, Any],
) -> Reading:
    """Her words as changes. Nothing is planned until she confirms them."""
    folder.mkdir(parents=True)
    task = AnswerTask(text, question, raw)
    result = await run_agent(
        answer_agent(),
        answer_input(task),
        folder,
        model=connect("travel_agent", "answer"),
        settings=settings_for("travel_agent"),
        facts=facts | {"agent": "travel_agent"},
        deps=task,
    )
    return result.output


async def plan_after(
    changes: Sequence[Change],
    raw: dict[str, Any],
    world: World,
    folder: Path,
    connect: Callable[[str, str], Model],
    *,
    facts: dict[str, Any],
) -> Decision:
    """The whole team from the start, on the scenario she changed. It may end with another question."""
    after = apply_changes(raw, changes)
    scenario: Scenario = scenario_from(after)
    result = await Team(scenario, world, folder, connect, facts=facts).run()
    if result.plan is None:
        return Decision(result.status, list(changes), after, None)
    problems = official_check(result.plan, after)[0]
    conditions = []
    if result.status == "feasible":
        conditions = _conditions(TripPlan.model_validate(result.plan), changes, raw, world)
    return Decision(result.status, list(changes), after, result.plan, conditions, problems)
