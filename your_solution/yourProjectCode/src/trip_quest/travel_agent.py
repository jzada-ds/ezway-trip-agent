"""The travel agent: picks the destination, sets the budget before booking, routes a veto and writes to the organizer.

It is asked for one decision at a time. Code shows what is open and refuses a choice that isn't. It never picks one.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field
from pydantic_ai import Agent, ModelRetry, NativeOutput, RunContext

from trip_quest.auditor import AuditVerdict
from trip_quest.claims import ITEM_ID, numbers_in
from trip_quest.facts import as_text, fact_sheet, weekday
from trip_quest.feasibility import Relaxation, Screening
from trip_quest.models import Narrative, PlannedTradeoff, Relaxable, Scenario, TripPlan
from trip_quest.planner import person_facts
from trip_quest.rules import destination_violations, money, price
from trip_quest.world import World

PROMPT = Path(__file__).parent / "prompts" / "travel_agent.md"
WANTED_ALTERNATIVES = 3
LEAST_ALTERNATIVES = 2
LONGEST_QUESTION = 600
"""In characters. She gets the full plans next to it, so the question only has to say what each one costs her."""


# --- what it decides -------------------------------------------------------------------------------------------------


class Assignment(BaseModel):
    fixed_cost_cap: int = Field(description="כמה מותר להוציא על כל מה שאינו פעילויות, לכל הנוסעים יחד")
    brief: str
    reason: str


class DestinationChoice(Assignment):
    destination: str


class Offer(Assignment):
    option: str


class Ranking(BaseModel):
    offers: list[Offer]


class RevisionRequest(BaseModel):
    change: Literal["plan", "reasons"]
    request: str
    reason: str


class Question(BaseModel):
    question: str


# --- the ways out of a scenario with no solution ---------------------------------------------------------------------


@dataclass(frozen=True)
class Option:
    id: str
    relaxes: Relaxable
    screening: Screening
    leaves_out: tuple[str, ...] = ()

    @property
    def destination(self) -> str:
        return self.screening.destination

    def name(self, scenario: Scenario, world: World) -> str:
        absent = " ובלי ".join(scenario.by_id[t].name for t in self.leaves_out)
        gives_up = {
            "budget": "בחריגה מהתקציב",
            "passport": "אחרי חידוש דרכון",
            "abroad_only": 'בלי הדרישה לחו"ל',
            "everyone_travels": f"בלי {absent}",
        }
        return f"{world.rules.destinations[self.destination].name}, {gives_up[self.relaxes]}"


def options_from(relaxations: Sequence[Relaxation]) -> list[Option]:
    pairs = [(r, s) for r in relaxations for s in r.destinations]
    return [Option(f"O{n}", r.relaxes, s, r.leaves_out) for n, (r, s) in enumerate(pairs, 1)]


def concession(option: Option, plan: TripPlan, scenario: Scenario, world: World) -> PlannedTradeoff:
    """What the organizer gives up, with exact numbers. Written by code, because this is what she decides on."""
    everyone = [t.id for t in scenario.travelers]
    blocked = destination_violations(plan.destination, everyone, scenario, world)
    cost = price(plan, scenario, world)
    person, reason = None, "; ".join(v.message for v in blocked)
    if option.relaxes == "budget":
        over = cost.total - scenario.group_budget_ils
        decision = f"הטיול עולה {money(cost.total)}, {money(over)} מעל התקציב של {money(scenario.group_budget_ils)}"
        # Giving up the budget also turns off the check of personal caps, so they are reported here.
        for t in scenario.travelers:
            cap = t.personal_budget_ils
            if cap is not None and t.id in plan.traveler_ids:
                paid = cost.per_traveler[t.id]
                side = f"חריגה של {money(paid - cap)}" if paid > cap else "בתוך התקרה"
                decision += f". החלק של {t.name}: {money(paid)} מול תקרה אישית של {money(cap)}, {side}"
        floor = option.screening.floor_total
        reason = f"בלי אף פעילות הטיול ליעד הזה עולה לפחות {money(floor)}" if floor else "אין אפשרות בתקציב"
    elif option.relaxes == "passport":
        blocked = [v for v in blocked if v.code == "passport"]
        names = ", ".join(scenario.by_id[t].name for v in blocked for t in v.traveler_ids)
        person = blocked[0].traveler_ids[0] if len(blocked) == 1 else None
        decision = f"החלופה אפשרית רק אם הדרכון יחודש לפני היציאה: {names}"
        reason = "; ".join(v.message for v in blocked)
    elif option.relaxes == "abroad_only":
        decision = 'הטיול הוא בארץ ולא בחו"ל'
    else:
        names = ", ".join(scenario.by_id[t].name for t in option.leaves_out)
        person = option.leaves_out[0] if len(option.leaves_out) == 1 else None
        decision = f"לא נוסעים: {names}"
        floor = option.screening.floor_total
        if not reason and floor:
            reason = f"העלות המינימלית בלי {names} היא {money(floor)}, והתקציב הוא {money(scenario.group_budget_ils)}"
    return PlannedTradeoff(traveler_id=person, issue="האילוץ שמוותרים עליו", decision=decision, reason=reason)


# --- what it reads ---------------------------------------------------------------------------------------------------


def _group(scenario: Scenario) -> str:
    trip = scenario.trip
    days = f"{weekday(trip.start_date)} {trip.start_date} עד {weekday(trip.end_date)} {trip.end_date}"
    lines = [f"{days}, {scenario.nights} לילות", f"תקציב לכל הקבוצה: {money(scenario.group_budget_ils)}"]
    return "\n".join([*lines, *(person_facts(t) for t in scenario.travelers)])


def _place(destination: str, scenario: Scenario, world: World) -> str:
    """What the place has to offer, without opening hours: choosing the hours is the planner's work."""
    menu = world.menu(destination)
    trip = scenario.trip
    known = fact_sheet([], scenario, world)
    runs = [
        t
        for t in menu.transport
        if (trip.start_date if t.direction == "outbound" else trip.end_date).weekday() in t.weekdays
    ]
    activities = [
        f"{a.name} ({a.category}, {money(a.price_pp)}, {a.steps} מדרגות, שקט: {'כן' if a.quiet else 'לא'}"
        + ("" if a.category != "food" else f", לצמחונים: {'כן' if a.vegetarian_ok else 'לא'}")
        + ")"
        for a in menu.activities
    ]
    parts = ["כרטיסים:", *(known[t.id] for t in runs), "מלונות:", *(known[h.id] for h in menu.hotels)]
    return "\n".join([*parts, f"פעילויות: {'; '.join(activities)}"])


def _price_floor(s: Screening) -> str:
    return f"הכול חוץ מפעילויות עולה לפחות {money(s.floor_total)}" if s.floor_total else ""


def _ruled_out(screenings: Sequence[Screening]) -> str:
    return "\n".join(f"- {v.message}" for s in screenings for v in s.violations) or "אין"


def destination_input(scenario: Scenario, world: World, screenings: Sequence[Screening]) -> str:
    blocks = [
        f"## [{s.destination}] {world.rules.destinations[s.destination].name}\n\n{_price_floor(s)}\n\n"
        f"{_place(s.destination, scenario, world)}"
        for s in screenings
        if s.open
    ]
    codes = ", ".join(s.destination for s in screenings if s.open)
    return (
        f"# ההחלטה: יעד\n\nבחר יעד אחד וקבע לו מסגרת תקציב. `destination` הוא הקוד בסוגריים: {codes}.\n\n# הקבוצה\n\n{_group(scenario)}\n\n"
        f"# יעדים שנפסלו\n\n{_ruled_out(screenings)}\n\n# יעדים פתוחים\n\n" + "\n\n".join(blocks)
    )


def ranking_input(scenario: Scenario, world: World, screenings: Sequence[Screening], options: Sequence[Option]) -> str:
    lines = [f"[{o.id}] {o.name(scenario, world)}. {_price_floor(o.screening)}" for o in options]
    places = dict.fromkeys(o.destination for o in options)
    blocks = [f"## {world.rules.destinations[d].name}\n\n{_place(d, scenario, world)}" for d in places]
    least = min(WANTED_ALTERNATIVES, len(options))
    return (
        f"# ההחלטה: חלופות\n\nאין תוכנית שעומדת בכל האילוצים. דרג לפחות {least} ויתורים, מהטוב ביותר. "
        f"`option` הוא הקוד בסוגריים, למשל {options[0].id}.\n\n"
        f"# הקבוצה\n\n{_group(scenario)}\n\n# למה אין פתרון\n\n{_ruled_out(screenings)}\n\n"
        f"# ויתורים שפותחים אפשרות\n\n" + "\n".join(lines) + "\n\n# היעדים\n\n" + "\n\n".join(blocks)
    )


@dataclass(frozen=True)
class Veto:
    scenario: Scenario
    world: World
    plan: TripPlan
    narrative: Narrative
    verdict: AuditVerdict
    round: int
    plan_is_broken: bool
    """Code found a rule that the plan itself breaks, so words can't fix it."""


def routing_input(veto: Veto) -> str:
    facts = fact_sheet([veto.plan], veto.scenario, veto.world)
    plan = as_text({k: v for k, v in facts.items() if k.startswith("P1") and k != "P1.unused"})
    reasons = "\n".join(f"{n}. {t.text}" for n, t in enumerate(veto.narrative.tradeoffs, 1))
    evidence = []
    for e in veto.verdict.evidence:
        source = "קוד" if e.source == "code" else "קריאה של סוכן הבקרה"
        view = "לשקול שוב את התוכנית" if e.owner == "planner" else "לתקן את הנימוק"
        shown = "".join(f"\n  [{k}] {v}" for k, v in e.facts.items())
        evidence.append(f"- {e.message}\n  מקור: {source}. דעת סוכן הבקרה: {view}.{shown}")
    return (
        f"# ההחלטה: פסילה\n\nהתוכנית נפסלה בסבב {veto.round} מתוך 3. החלט מה מחזירים לתיקון.\n\n"
        f"# הראיות\n\n" + "\n".join(evidence) + f"\n\n# התוכנית\n\n{plan}\n\n# הנימוקים\n\n{reasons or 'אין'}"
    )


@dataclass(frozen=True)
class Alternative:
    option: Option
    name: str
    plan: TripPlan


@dataclass(frozen=True)
class QuestionTask:
    scenario: Scenario
    world: World
    alternatives: Sequence[Alternative]
    rejected: str = ""
    """The question that was vetoed, and why."""

    @property
    def facts(self) -> str:
        blocks = []
        for n, a in enumerate(self.alternatives, 1):
            cost = price(a.plan, self.scenario, self.world)
            tradeoffs = "\n".join(f"- {t.issue}. {t.decision}. {t.reason}" for t in a.plan.tradeoffs)
            blocks.append(f"## חלופה {n}: {a.name}\n\nעלות: {money(cost.total)}\n{tradeoffs}")
        return "\n\n".join(blocks)


def question_input(task: QuestionTask) -> str:
    before = f"\n\n# השאלה הקודמת נפסלה\n\n{task.rejected}" if task.rejected else ""
    return (
        f"# ההחלטה: שאלה למארגנת\n\nכל החלופות נבדקו ואושרו. נסח שאלה אחת.\n\n# התקציב\n\n"
        f"{money(task.scenario.group_budget_ils)}\n\n# החלופות\n\n{task.facts}{before}"
    )


# --- the agent, one decision at a time -------------------------------------------------------------------------------


def _agent[D, T: BaseModel](answer: type[T], given: type[D]) -> Agent[D, T]:
    return Agent(output_type=NativeOutput(answer), instructions=PROMPT.read_text("utf-8"), deps_type=given, retries=2)


def _check_assignment(a: Assignment, scenario: Scenario, screening: Screening, ceiling: int | None) -> None:
    if any(str(t.passport_expires) in a.brief for t in scenario.travelers):
        raise ModelRetry("סוכן התכנון לא מקבל פרטי דרכון. מחק אותם מה-brief")
    floor = screening.floor_total or 0
    if a.fixed_cost_cap < floor:
        raise ModelRetry(f"המסגרת {money(a.fixed_cost_cap)} נמוכה מהמינימום ליעד הזה, {money(floor)}")
    if ceiling is not None and a.fixed_cost_cap > ceiling:
        raise ModelRetry(f"המסגרת {money(a.fixed_cost_cap)} גבוהה מתקציב הקבוצה, {money(ceiling)}")


def destination_agent() -> Agent[tuple[Scenario, list[Screening]], DestinationChoice]:
    agent = _agent(DestinationChoice, tuple)

    @agent.output_validator
    def is_open(ctx: RunContext, choice: DestinationChoice) -> DestinationChoice:
        scenario, screenings = ctx.deps
        found = {s.destination: s for s in screenings if s.open}
        if choice.destination not in found:
            raise ModelRetry(f"היעד צריך להיות אחד מהפתוחים: {', '.join(found)}")
        _check_assignment(choice, scenario, found[choice.destination], scenario.group_budget_ils)
        return choice

    return agent


def ranking_agent() -> Agent[tuple[Scenario, list[Option]], Ranking]:
    agent = _agent(Ranking, tuple)

    @agent.output_validator
    def usable(ctx: RunContext, ranking: Ranking) -> Ranking:
        scenario, options = ctx.deps
        known, chosen = {o.id: o for o in options}, [o.option for o in ranking.offers]
        if unknown := [o for o in chosen if o not in known]:
            raise ModelRetry(f"אין ויתור כזה: {', '.join(unknown)}. הקיימים: {', '.join(known)}")
        least = min(WANTED_ALTERNATIVES, len(options))
        if len(set(chosen)) != len(chosen) or len(chosen) < least:
            raise ModelRetry(f"נדרשים לפחות {least} ויתורים, כל אחד פעם אחת")
        for offer in ranking.offers:
            option = known[offer.option]
            ceiling = None if option.relaxes == "budget" else scenario.group_budget_ils
            _check_assignment(offer, scenario, option.screening, ceiling)
        return ranking

    return agent


def routing_agent() -> Agent[Veto, RevisionRequest]:
    agent = _agent(RevisionRequest, Veto)

    @agent.output_validator
    def fits(ctx: RunContext[Veto], request: RevisionRequest) -> RevisionRequest:
        if ctx.deps.plan_is_broken and request.change == "reasons":
            raise ModelRetry("התוכנית עצמה מפרה כלל, ולכן תיקון של הנימוקים לא יספיק. change צריך להיות plan.")
        return request

    return agent


def require_clear_question(task: QuestionTask, text: str) -> None:
    if text.count("?") != 1 or not text.strip().endswith("?"):
        raise ModelRetry("נדרש סימן שאלה אחד, בסוף הטקסט")
    if len(text) > LONGEST_QUESTION:
        raise ModelRetry(f"ההודעה ארוכה מדי: {len(text)} תווים, ומותר עד {LONGEST_QUESTION}. השאר לכל חלופה משפט או שניים")
    if codes := ITEM_ID.findall(text):
        raise ModelRetry(f"המארגנת לא מכירה קודים. כתוב שמות במקום {', '.join(codes)}")
    places = {task.world.rules.destinations[a.option.destination].name for a in task.alternatives}
    if missing := [p for p in places if p not in text]:
        raise ModelRetry(f"השאלה צריכה להזכיר את כל החלופות. חסר: {', '.join(missing)}")
    known = numbers_in(f"{task.facts} {money(task.scenario.group_budget_ils)}")
    if extra := sorted(numbers_in(text) - known):
        raise ModelRetry(f"המספרים האלה לא מופיעים באף חלופה: {', '.join(extra)}")


def question_agent() -> Agent[QuestionTask, Question]:
    agent = _agent(Question, QuestionTask)

    @agent.output_validator
    def one_clear_question(ctx: RunContext[QuestionTask], answer: Question) -> Question:
        require_clear_question(ctx.deps, answer.question)
        return answer

    return agent
