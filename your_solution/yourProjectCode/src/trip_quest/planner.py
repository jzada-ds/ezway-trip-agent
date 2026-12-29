"""The planner: decides on transport, rooms and days as one decision, and says why.

Code prices a draft and names the rules it breaks. It never proposes one, and a bad draft goes back to the planner.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from fractions import Fraction
from pathlib import Path
from typing import Any

from pydantic import BaseModel
from pydantic_ai import Agent, ModelRetry, NativeOutput, RunContext
from pydantic_ai.models import Model
from pydantic_ai.settings import ModelSettings

from trip_quest.agent_runs import run_agent
from trip_quest.claims import check_narrative
from trip_quest.facts import as_text, fact_sheet, weekday
from trip_quest.models import Draft, Hotel, Narrative, Relaxable, Scenario, Traveler, TripPlan
from trip_quest.quotes import UnknownChoice, cost_after, quote
from trip_quest.rules import DraftError, Violation, assemble, check, money
from trip_quest.world import World

PROMPT = Path(__file__).parent / "prompts" / "planner.md"
MAX_ROUNDS = 3
"""The first proposal counts as round 1."""
MISSING_CLAIM = {"unsupported_item", "unsupported_number"}
ADD_A_CLAIM = (
    "לכל פריט, מחיר, שעה או מספר מדרגות שמוזכרים בנימוק נדרשת טענה באותו נימוק. "
    "הוסף טענה עם המזהה של הפריט, למשל `uses` למי שמשתמש בו, או מחק את האזכור. אל תשנה את התוכנית בגלל זה."
)


class Proposal(BaseModel):
    draft: Draft
    narrative: Narrative
    """The reasons come from the agent that decided, so nobody has to guess them later."""


@dataclass
class PlanTask:
    scenario: Scenario
    world: World
    destination: str
    going: tuple[str, ...] = ()
    relaxes: tuple[Relaxable, ...] = ()
    quoted: TripPlan | None = field(default=None, compare=False)
    """The last draft the planner asked a price for."""
    keep: Draft | None = field(default=None, compare=False)
    """The approved choices, when only the reasons are open."""

    def __post_init__(self) -> None:
        self.going = self.going or tuple(t.id for t in self.scenario.travelers)


@dataclass(frozen=True)
class Round:
    round: int
    proposal: Proposal
    plan: TripPlan
    violations: list[Violation]


def person_facts(t: Traveler) -> str:
    cap = "אין" if t.personal_budget_ils is None else money(t.personal_budget_ils)
    steps = "אין" if t.max_steps is None else f"עד {t.max_steps}"
    diet = "כן" if t.dietary == "vegetarian" else "לא"
    wishes = ", ".join(t.wishes) or "אין"
    return f"{t.name}. רצונות: {wishes}. צמחוני/ת: {diet}. מגבלת מדרגות: {steps}. תקרה אישית: {cap}"


def planner_facts(task: PlanTask) -> dict[str, str]:
    """The planner's own field only: one destination, and no passports."""
    scenario, world = task.scenario, task.world
    place = world.rules.destinations[task.destination]
    days = [scenario.trip.start_date + timedelta(days=n) for n in range(scenario.nights + 1)]
    known = fact_sheet([], scenario, world)
    menu = world.menu(task.destination)
    fees = sum(world.rules.documents[d].fee_pp_ils for d in place.documents)
    return {
        "trip": f"{', '.join(f'{weekday(d)} {d}' for d in days)}. {scenario.nights} לילות",
        "budget": f"תקציב לכל הנוסעים יחד: {money(scenario.group_budget_ils)}",
        task.destination: f"{place.name}. קבועים לכל נוסע: מסמכים {money(fees)}, "
        f"תחבורה מקומית {money(place.local_transport_pp_per_day * len(days))} לכל הטיול",
        **{t.id: person_facts(t) for t in scenario.travelers if t.id in task.going},
        **{x.id: known[x.id] for group in menu for x in group},
    }


def planner_input(task: PlanTask) -> str:
    name = task.world.rules.destinations[task.destination].name
    facts = as_text(planner_facts(task))
    return f"# המשימה\n\nתכנן את הטיול ל-{name} ({task.destination}).\n\n# נתונים\n\n{facts}"


def revision_input(
    task: PlanTask,
    last: Round,
    *,
    problems: Sequence[str] = (),
    request: str = "",
    only_reasons: bool = False,
) -> str:
    """The same task again, with the last proposal and what was wrong with it."""
    problems = "\n".join(f"- {p}" for p in problems or [v.message for v in last.violations])
    ending = (
        "התוכנית עצמה לא משתנה. החזר את `tradeoffs` ואת `wishes` במלואם.\n"
        "- נימוק שלא נפסל: העתק מילה במילה, עם אותן טענות.\n"
        "- משפט שנפסל: מחק אותו, או כתוב במקומו שזו החלטה שלך. אל תחפש סיבה אחרת במקום זו שנפסלה, "
        "כי גם היא תיבדק. אם הטעות היא פרט, כמו יום או שם, תקן רק אותו.\n"
        "- נימוק שהתרוקן מתוכן: מחק את כולו, חוץ מנימוק על רצון שלא נענה."
        if only_reasons
        else "תקן את הבעיות האלה והחזר הצעה מלאה."
    )
    asked = f"סוכן הנסיעות מבקש: {request}\n\n" if request else ""
    before = json.dumps(last.proposal.model_dump(mode="json", exclude_none=True), ensure_ascii=False)
    return (
        f"{planner_input(task)}\n\n# ההצעה הקודמת שלך (סבב {last.round})\n\n{before}\n\n"
        f"# למה היא נפסלה\n\n{problems}\n\n{asked}{ending}"
    )


def price_draft(task: PlanTask, draft: Draft) -> str:
    try:
        task.quoted = assemble(draft, task.scenario, task.world)
    except DraftError as error:
        return str(error)
    return quote(task.quoted, task.scenario, task.world, task.relaxes)


def price_change(task: PlanTask, item_ids: list[str], traveler_id: str) -> str:
    if task.quoted is None:
        return "קודם צריך לתמחר טיוטה ב-quote_draft"
    try:
        return cost_after(task.quoted, task.scenario, task.world, item_ids, traveler_id)
    except UnknownChoice as error:
        return str(error)


def _planner[T: BaseModel](answer: type[T]) -> Agent[PlanTask, T]:
    agent = Agent(output_type=NativeOutput(answer), instructions=PROMPT.read_text("utf-8"), deps_type=PlanTask, retries=2)

    @agent.tool
    def quote_draft(ctx: RunContext[PlanTask], draft: Draft) -> str:
        """מחיר של טיוטה מלאה: סך הכול, לכל מטייל, ואילו כללים היא מפרה.

        Args:
            draft: הטיוטה לתמחור.
        """
        return price_draft(ctx.deps, draft)

    @agent.tool
    def what_if(ctx: RunContext[PlanTask], item_ids: list[str], traveler_id: str = "") -> str:
        """העלות אם מטייל אחד, או כולם כש-traveler_id ריק, ישתמשו גם בפריטים האלה. ביחס לטיוטה האחרונה שתומחרה.

        כרטיס מחליף את הכרטיס באותו כיוון, מלון מחליף את המלון של כל החדר, ופעילות מתווספת.

        Args:
            item_ids: מזהים של כרטיסים, מלונות או פעילויות.
            traveler_id: מזהה מטייל, או ריק.
        """
        return price_change(ctx.deps, item_ids, traveler_id)

    return agent


def _every_mention_has_a_claim(task: PlanTask, narrative: Narrative, plan: TripPlan, *, last_attempt: bool) -> None:
    found = check_narrative(narrative, plan, task.scenario, task.world)
    missing = [v.message for v in found if v.code in MISSING_CLAIM]
    # On the last attempt it goes out as it is, and becomes a veto like any other.
    if missing and not last_attempt:
        raise ModelRetry("\n".join([*missing, ADD_A_CLAIM]))


def require_usable(task: PlanTask, proposal: Proposal, *, last_attempt: bool) -> None:
    """Only what makes a proposal unreadable or unfinished. A broken rule or a false claim costs a round."""
    if proposal.draft.destination != task.destination:
        raise ModelRetry(f"היעד נקבע במשימה: {task.destination}")
    try:
        plan = assemble(proposal.draft, task.scenario, task.world)
    except DraftError as error:
        raise ModelRetry(str(error)) from error
    _every_mention_has_a_claim(task, proposal.narrative, plan, last_attempt=last_attempt)


def planner_agent() -> Agent[PlanTask, Proposal]:
    agent = _planner(Proposal)

    @agent.output_validator
    def usable(ctx: RunContext[PlanTask], proposal: Proposal) -> Proposal:
        require_usable(ctx.deps, proposal, last_attempt=ctx.last_attempt)
        return proposal

    return agent


def reasons_agent() -> Agent[PlanTask, Narrative]:
    """The same planner, when its choices stand and only what it wrote about them was wrong."""
    agent = _planner(Narrative)

    @agent.output_validator
    def usable(ctx: RunContext[PlanTask], narrative: Narrative) -> Narrative:
        plan = assemble(ctx.deps.keep, ctx.deps.scenario, ctx.deps.world)
        _every_mention_has_a_claim(ctx.deps, narrative, plan, last_attempt=ctx.last_attempt)
        return narrative

    return agent


def judge_proposal(task: PlanTask, proposal: Proposal, number: int) -> Round:
    plan = assemble(proposal.draft, task.scenario, task.world)
    plan = plan.model_copy(update={"relaxes": list(task.relaxes) or None})
    found = check(plan, task.scenario, task.world, relaxes=task.relaxes).hard
    found = found + [v for v in check_narrative(proposal.narrative, plan, task.scenario, task.world) if v.severity == "hard"]
    return Round(number, proposal, plan, found)


async def propose_until_legal(
    task: PlanTask, folder: Path, *, model: Model, settings: ModelSettings, facts: dict[str, Any]
) -> list[Round]:
    """The planner on its own, with code as the only critic."""
    rounds: list[Round] = []
    while len(rounds) < MAX_ROUNDS and (not rounds or rounds[-1].violations):
        number = len(rounds) + 1
        prompt = revision_input(task, rounds[-1]) if rounds else planner_input(task)
        where = folder / f"round-{number}"
        where.mkdir()
        task.quoted = None
        result = await run_agent(
            planner_agent(), prompt, where, model=model, settings=settings, facts=facts | {"round": number}, deps=task
        )
        rounds.append(judge_proposal(task, result.output, number))
    return rounds


def choices_open(task: PlanTask) -> dict[str, Any]:
    """How much the rules leave to decide. A decision with one option is not a decision, and has to be reported so."""
    scenario, world, menu = task.scenario, task.world, task.world.menu(task.destination)
    people = [scenario.by_id[t] for t in task.going]
    place = world.rules.destinations[task.destination]

    def suits(person: Traveler, item: Any) -> bool:
        meat = not isinstance(item, Hotel) and item.category == "food" and not item.vegetarian_ok
        too_many = person.max_steps is not None and item.steps > person.max_steps
        return not too_many and not (meat and person.dietary == "vegetarian")

    # The cheapest possible bed for each person, as half of a double room.
    beds = [
        min(Fraction(h.room_price_per_night["double"], 2) for h in menu.hotels if suits(p, h)) * scenario.nights
        for p in people
    ]
    fixed = sum(world.rules.documents[d].fee_pp_ils for d in place.documents)
    fixed += place.local_transport_pp_per_day * (scenario.nights + 1)

    def affordable(fare: int) -> bool:
        each = [bed + fixed + fare for bed in beds]
        caps = all(p.personal_budget_ils is None or cost <= p.personal_budget_ils for p, cost in zip(people, each, strict=True))
        return caps and sum(each) <= scenario.group_budget_ils

    outbound = [t for t in menu.transport if t.direction == "outbound"]
    back = [t for t in menu.transport if t.direction == "return"]
    days = [scenario.trip.start_date + timedelta(days=n) for n in range(scenario.nights + 1)]
    return {
        "transport_pairs": sum(affordable(a.price_pp + b.price_pp) for a in outbound for b in back),
        "hotels": {p.id: sum(suits(p, h) for h in menu.hotels) for p in people},
        "activities_by_day": {str(d): sum(a.hours_on(d) is not None for a in menu.activities) for d in days},
    }


def proposals_differ(rounds: Sequence[Round]) -> bool:
    """Whether a veto changed the plan itself and not only its words."""
    return len({r.proposal.draft.model_dump_json() for r in rounds}) > 1
