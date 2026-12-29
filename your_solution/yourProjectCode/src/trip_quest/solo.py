"""The team's data, tools, code checks and rounds in the hands of one agent. Used only for comparison.

It exists to answer one question: what does splitting the work between agents add, once everything else is equal?
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel
from pydantic_ai import Agent, ModelRetry, NativeOutput, RunContext

from trip_quest.agent_runs import MAX_REQUESTS
from trip_quest.facts import as_text
from trip_quest.feasibility import Screening, relaxation_options, screen
from trip_quest.models import Draft, Scenario
from trip_quest.orchestrator import Flow, as_alternative, task_for
from trip_quest.planner import (
    MAX_ROUNDS,
    PlanTask,
    Proposal,
    Round,
    judge_proposal,
    planner_facts,
    price_change,
    price_draft,
    require_usable,
)
from trip_quest.travel_agent import (
    LEAST_ALTERNATIVES,
    WANTED_ALTERNATIVES,
    Alternative,
    Option,
    QuestionTask,
    options_from,
    require_clear_question,
)
from trip_quest.world import World

SOLO = "solo"
PROMPT = Path(__file__).parent / "prompts" / "solo.md"
SCHEMA_RETRIES = 2
PARTS = WANTED_ALTERNATIVES + 1
"""Three plans and a question. The team asks for them one at a time and gives each its own requests and retries, so one
answer that holds all of them gets the same number in total."""
ALL_IN_ONE_MAX_TOKENS = 128_000
"""The most the model can write in one answer. Four times the planner's limit would be more than that."""


class SoloAlternative(Proposal):
    option: str


class SoloAlternatives(BaseModel):
    alternatives: list[SoloAlternative]
    question: str


Answer = Proposal | SoloAlternatives


@dataclass
class SoloTask:
    scenario: Scenario
    world: World
    screenings: list[Screening]
    options: dict[str, Option]
    """Empty when some destination is open."""
    plans: dict[str, PlanTask] = field(default_factory=dict)
    """By destination, or by option when nothing is open."""

    def tasks_of(self, answer: Answer) -> list[tuple[str, Proposal]]:
        if isinstance(answer, SoloAlternatives):
            return [(a.option, a) for a in answer.alternatives]
        return [(answer.draft.destination, answer)]

    def alternatives(self, rounds: list[tuple[str, Round]]) -> list[Alternative]:
        return [as_alternative(self.options[key], r, self.scenario, self.world) for key, r in rounds]

    def name(self, key: str) -> str:
        return self.options[key].name(self.scenario, self.world) if key in self.options else ""


def solo_task(scenario: Scenario, world: World) -> SoloTask:
    """Code decides whether a trip is possible, exactly as it does for the team."""
    screenings = screen(scenario, world)
    if is_open := [s.destination for s in screenings if s.open]:
        return SoloTask(scenario, world, screenings, {}, {d: PlanTask(scenario, world, d) for d in is_open})
    options = {o.id: o for o in options_from(relaxation_options(scenario, world))}
    return SoloTask(scenario, world, screenings, options, {k: task_for(o, scenario, world) for k, o in options.items()})


def solo_input(task: SoloTask) -> str:
    facts: dict[str, str] = {}
    for plan in task.plans.values():
        facts |= planner_facts(plan)
    closed = "\n".join(f"- {v.message}" for s in task.screenings for v in s.violations) or "אין"
    places = task.world.rules.destinations

    def floor(s: Screening) -> str:
        return f"הכול חוץ מפעילויות עולה לפחות {s.floor_total:,} ש\"ח" if s.floor_total else ""

    if task.options:
        ways = "\n".join(f"[{o.id}] {task.name(o.id)}. {floor(o.screening)}" for o in task.options.values())
        wanted = min(WANTED_ALTERNATIVES, len(task.options))
        job = (
            f"אין תוכנית שעומדת בכל האילוצים. תכנן {wanted} חלופות ונסח שאלה אחת. "
            f"`option` הוא הקוד בסוגריים, למשל {next(iter(task.options))}."
        )
        middle = f"# ויתורים שפותחים אפשרות\n\n{ways}"
    else:
        lines = "\n".join(f"[{s.destination}] {places[s.destination].name}. {floor(s)}" for s in task.screenings if s.open)
        job = f"בחר יעד ותכנן את הטיול. היעד הוא אחד מהקודים האלה: {', '.join(task.plans)}."
        middle = f"# יעדים פתוחים\n\n{lines}"
    return f"# המשימה\n\n{job}\n\n# מה נפסל, ולמה\n\n{closed}\n\n{middle}\n\n# נתונים\n\n{as_text(facts)}"


def solo_revision(task: SoloTask, answer: Answer, number: int, problems: list[str]) -> str:
    before = json.dumps(answer.model_dump(mode="json", exclude_none=True), ensure_ascii=False)
    ending = "תקן את הבעיות האלה והחזר תשובה מלאה."
    if task.options:
        ending += f" מותר גם להחליף חלופה או לוותר עליה, כל עוד נשארות לפחות {LEAST_ALTERNATIVES}."
    listed = "\n".join(f"- {p}" for p in problems)
    return (
        f"{solo_input(task)}\n\n# ההצעה הקודמת שלך (סבב {number})\n\n{before}\n\n"
        f"# למה היא נפסלה\n\n{listed}\n\n{ending}"
    )


def solo_agent(task: SoloTask) -> Agent[SoloTask, Any]:
    parts = PARTS if task.options else 1
    agent = Agent(
        output_type=NativeOutput(SoloAlternatives if task.options else Proposal),
        instructions=PROMPT.read_text("utf-8"),
        deps_type=SoloTask,
        retries=SCHEMA_RETRIES * parts,
    )

    def unknown(plan: str) -> str:
        return f"אין תוכנית {plan}. האפשרויות: {', '.join(task.plans)}"

    @agent.tool
    def quote_draft(ctx: RunContext[SoloTask], plan: str, draft: Draft) -> str:
        """מחיר של טיוטה מלאה: סך הכול, לכל מטייל, ואילו כללים היא מפרה.

        Args:
            plan: קוד היעד, או קוד הוויתור כשאין פתרון.
            draft: הטיוטה לתמחור.
        """
        return price_draft(ctx.deps.plans[plan], draft) if plan in ctx.deps.plans else unknown(plan)

    @agent.tool
    def what_if(ctx: RunContext[SoloTask], plan: str, item_ids: list[str], traveler_id: str = "") -> str:
        """העלות אם מטייל אחד, או כולם כש-traveler_id ריק, ישתמשו גם בפריטים האלה. ביחס לטיוטה האחרונה שתומחרה.

        כרטיס מחליף את הכרטיס באותו כיוון, מלון מחליף את המלון של כל החדר, ופעילות מתווספת.

        Args:
            plan: קוד היעד, או קוד הוויתור כשאין פתרון.
            item_ids: מזהים של כרטיסים, מלונות או פעילויות.
            traveler_id: מזהה מטייל, או ריק.
        """
        return price_change(ctx.deps.plans[plan], item_ids, traveler_id) if plan in ctx.deps.plans else unknown(plan)

    @agent.output_validator
    def usable(ctx: RunContext[SoloTask], answer: Answer) -> Answer:
        pairs = ctx.deps.tasks_of(answer)
        keys = [key for key, _ in pairs]
        if wrong := [k for k in keys if k not in ctx.deps.plans]:
            raise ModelRetry(f"אין אפשרות כזו: {', '.join(wrong)}. הקיימות: {', '.join(ctx.deps.plans)}")
        if ctx.deps.options and (len(set(keys)) != len(keys) or not LEAST_ALTERNATIVES <= len(keys) <= WANTED_ALTERNATIVES):
            raise ModelRetry(f"נדרשות {LEAST_ALTERNATIVES} עד {WANTED_ALTERNATIVES} חלופות, כל ויתור פעם אחת")
        for key, proposal in pairs:
            try:
                require_usable(ctx.deps.plans[key], proposal, last_attempt=ctx.last_attempt)
            except ModelRetry as error:
                raise ModelRetry(f"{key}: {error.message}") from error
        if isinstance(answer, SoloAlternatives):
            passed = ctx.deps.alternatives([(key, judge_proposal(ctx.deps.plans[key], p, 1)) for key, p in pairs])
            require_clear_question(QuestionTask(ctx.deps.scenario, ctx.deps.world, passed), answer.question)
        return answer

    return agent


class Solo(Flow):
    async def _decide(self) -> tuple[str, dict[str, Any] | None]:
        task = solo_task(self.scenario, self.world)
        self.report |= {"options_open": len(task.options), "plan_changed_after_check": False}
        if len(task.plans) < (1 if any(s.open for s in task.screenings) else LEAST_ALTERNATIVES):
            return "unresolved", None
        drafts: list[dict[str, Any]] = []
        prompt = solo_input(task)
        for number in range(1, MAX_ROUNDS + 1):
            for plan in task.plans.values():
                plan.quoted = None
            limits = {}
            if task.options:
                limits = {"max_requests": MAX_REQUESTS * PARTS, "max_tokens": ALL_IN_ONE_MAX_TOKENS}
            answer = await self._ask(SOLO, f"round-{number}", solo_agent(task), prompt, task, **limits)
            rounds = [(key, judge_proposal(task.plans[key], p, number)) for key, p in task.tasks_of(answer)]
            drafts.append({key: r.proposal.draft for key, r in rounds})
            self.report["rounds"] |= {task.name(key) or key: number for key, _ in rounds}
            self.report["plan_changed_after_check"] |= drafts[-1] != drafts[0]
            problems = [
                f"{task.name(key)}: {v.message}" if task.options else v.message for key, r in rounds for v in r.violations
            ]
            if not problems:
                if isinstance(answer, SoloAlternatives):
                    return "infeasible", self._infeasible(task.screenings, task.alternatives(rounds), answer.question)
                return "feasible", self._feasible(rounds[0][1])
            self.report["problems"] = [*self.report.get("problems", []), {"round": number, "found": problems}]
            prompt = solo_revision(task, answer, number, problems)
        return "unresolved", None
