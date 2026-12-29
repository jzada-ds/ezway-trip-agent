"""The auditor: the only agent that may veto.

Two readings meet here. Code checks the plan and the author's structured claims. The model reads the words themselves,
without seeing those claims, and judges what code can't. A veto needs evidence, and neither reading can cancel the other.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, Field
from pydantic_ai import Agent, ModelRetry, NativeOutput, RunContext

from trip_quest.claims import check_narrative
from trip_quest.explanations import Sentence, number, tradeoff_texts
from trip_quest.facts import as_text, fact_sheet
from trip_quest.models import Narrative, Relaxable, Scenario, TripPlan
from trip_quest.quotes import UnknownChoice, cost_after
from trip_quest.rules import Owner, Violation, check
from trip_quest.world import World

PROMPT = Path(__file__).parent / "prompts" / "auditor.md"


def statements(narratives: Sequence[Narrative], scenario: Scenario, question: str | None = None) -> list[Sentence]:
    """What the auditor reads, numbered. The author's structured claims are left out on purpose."""
    parts = []
    for n, narrative in enumerate(narratives, 1):
        name = f"תוכנית P{n}"
        parts += tradeoff_texts({"tradeoffs": [t.model_dump() for t in narrative.tradeoffs]}, name)
        for wish in narrative.wishes:
            if wish.met:
                person = scenario.by_id.get(wish.traveler_id)
                by = person.name if person else wish.traveler_id
                parts.append((f"{name}, רצון", f"הרצון '{wish.wish}' של {by} מומש על ידי {', '.join(wish.item_ids)}"))
    if question:
        parts.append(("שאלה למארגנת", question))
    return number(parts)


@dataclass(frozen=True)
class AuditTask:
    scenario: Scenario
    world: World
    plans: list[TripPlan]
    narratives: list[Narrative]
    relaxes: tuple[Relaxable, ...] = ()
    facts: dict[str, str] = field(default_factory=dict)
    sentences: list[Sentence] = field(default_factory=list)

    @classmethod
    def of(
        cls,
        scenario: Scenario,
        world: World,
        plans: list[TripPlan],
        narratives: list[Narrative],
        *,
        relaxes: tuple[Relaxable, ...] = (),
        question: str | None = None,
    ) -> AuditTask:
        facts = fact_sheet(plans, scenario, world)
        return cls(scenario, world, plans, narratives, relaxes, facts, statements(narratives, scenario, question))


# --- what the model decides ----------------------------------------------------------------------------------------


def _only_the_id(text: str) -> str:
    """Models tend to copy the whole line, `[id] text`. Only the id is used, the text comes from the fact sheet."""
    line = re.match(r"\s*\[([^\]]+)\]", text)
    return (line[1] if line else text).strip()


FactIds = Annotated[
    list[Annotated[str, BeforeValidator(_only_the_id)]],
    Field(description="המזהים בלבד, כפי שהם כתובים בתוך הסוגריים המרובעים. בלי הטקסט של העובדה."),
]


class Finding(BaseModel):
    n: int
    fact_ids: FactIds
    finding: str
    status: Literal["supported", "contradicted", "unsupported", "opinion"]
    remedy: Literal["none", "reword", "reconsider"]


class Remark(BaseModel):
    text: str
    fact_ids: FactIds


class Review(BaseModel):
    findings: list[Finding]
    concerns: list[Remark]


# --- what leaves the auditor -----------------------------------------------------------------------------------------


class Evidence(BaseModel):
    source: Literal["code", "auditor"]
    owner: Owner
    """Who has to fix it."""
    message: str
    facts: dict[str, str] = {}


class AuditVerdict(BaseModel):
    decision: Literal["approve", "veto"]
    evidence: list[Evidence]
    concerns: list[Evidence]


def auditor_input(task: AuditTask) -> str:
    lines = "\n".join(f"{s.n}. ({s.place}) {s.text}" for s in task.sentences)
    return f"# עובדות\n\n{as_text(task.facts)}\n\n# משפטים לבדיקה\n\n{lines}"


def auditor_agent() -> Agent[AuditTask, Review]:
    agent = Agent(
        output_type=NativeOutput(Review), instructions=PROMPT.read_text("utf-8"), deps_type=AuditTask, retries=2
    )

    @agent.tool
    def cost_with(ctx: RunContext[AuditTask], plan: str, item_ids: list[str], traveler_id: str = "") -> str:
        """העלות של תוכנית אם מטייל אחד, או כל הנוסעים כש-traveler_id ריק, ישתמשו גם בפריטים האלה.

        כרטיס מחליף את הכרטיס באותו כיוון, מלון מחליף את המלון של כל החדר, ופעילות מתווספת.

        Args:
            plan: שם התוכנית, למשל P1.
            item_ids: מזהים של כרטיסים, מלונות או פעילויות ביעד של התוכנית.
            traveler_id: מזהה מטייל, או ריק.
        """
        return cost_answer(ctx.deps, plan, item_ids, traveler_id)

    @agent.output_validator
    def grounded(ctx: RunContext[AuditTask], review: Review) -> Review:
        expected, given = [s.n for s in ctx.deps.sentences], [f.n for f in review.findings]
        if given != expected:
            raise ModelRetry(f"נדרש ממצא אחד לכל משפט, לפי הסדר, מ-1 עד {len(expected)}. התקבלו: {given}")
        for f in review.findings:
            if f.status == "contradicted":
                if unknown := [i for i in f.fact_ids if i not in ctx.deps.facts]:
                    raise ModelRetry(f"משפט {f.n}: המזהים האלה לא קיימים בעובדות: {', '.join(unknown)}")
                if not (f.fact_ids and f.finding.strip() and f.remedy != "none"):
                    raise ModelRetry(
                        f"משפט {f.n}: פסילה צריכה מזהי עובדות, הסבר ב-finding ו-remedy שהוא לא none. "
                        "אם אין עובדה שסותרת את המשפט, הוא לא contradicted."
                    )
        return review

    return agent


def cost_answer(task: AuditTask, plan: str, item_ids: list[str], traveler_id: str) -> str:
    names = [f"P{n}" for n in range(1, len(task.plans) + 1)]
    if plan not in names:
        return f"אין תוכנית {plan}. התוכניות: {', '.join(names)}"
    chosen = task.plans[names.index(plan)]
    try:
        answer = cost_after(chosen, task.scenario, task.world, item_ids, traveler_id)
    except UnknownChoice as error:
        return str(error)
    # A calculation is evidence too, so it gets an id like every other fact.
    name = f"calc-{sum(i.startswith('calc-') for i in task.facts) + 1}"
    task.facts[name] = f"{plan} עם {', '.join(item_ids)} ל-{traveler_id or 'כולם'}: {answer}"
    return f"[{name}] {task.facts[name]}"


def check_by_code(task: AuditTask) -> list[Violation]:
    """Every rule of the plan, and every structured claim of its author."""
    found = []
    for plan, narrative in zip(task.plans, task.narratives, strict=True):
        found += check(plan, task.scenario, task.world, relaxes=task.relaxes).violations
        found += check_narrative(narrative, plan, task.scenario, task.world)
    return found


def decide(task: AuditTask, violations: Sequence[Violation], review: Review | None) -> AuditVerdict:
    """The final word. `review` may be missing only when code already found a reason to veto."""
    evidence = [Evidence(source="code", owner=v.owner, message=v.message) for v in violations if v.severity == "hard"]
    concerns = [Evidence(source="code", owner=v.owner, message=v.message) for v in violations if v.severity != "hard"]
    if review is None:
        if not evidence:
            raise ValueError("the reasons were not read, so the plan can't be approved")
        return AuditVerdict(decision="veto", evidence=evidence, concerns=concerns)
    for f in review.findings:
        if f.status not in ("contradicted", "unsupported"):
            continue
        sentence = task.sentences[f.n - 1]
        entry = Evidence(
            source="auditor",
            owner="planner" if f.remedy == "reconsider" else "travel_agent",
            message=f"{sentence.place}: '{sentence.text}'. {f.finding}",
            facts={i: task.facts[i] for i in f.fact_ids if i in task.facts},
        )
        (evidence if f.status == "contradicted" else concerns).append(entry)
    for remark in review.concerns:
        facts = {i: task.facts[i] for i in remark.fact_ids if i in task.facts}
        concerns.append(Evidence(source="auditor", owner="travel_agent", message=remark.text, facts=facts))
    return AuditVerdict(decision="veto" if evidence else "approve", evidence=evidence, concerns=concerns)
