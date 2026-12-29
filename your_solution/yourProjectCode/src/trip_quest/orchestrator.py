"""Runs the team from a scenario to an answer. Code keeps the order, the rounds and the record. Agents decide.

Nothing here repairs a proposal or replaces it. What doesn't pass goes back to the agent that made it, with evidence.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic_ai import Agent
from pydantic_ai.exceptions import (
    ModelConnectionError,
    ModelEmptyResponseError,
    ModelInvalidResponseError,
    ModelQuotaExceededError,
    ModelRateLimitError,
    ModelRequestRejectedError,
    ModelRequestTimeout,
    ModelServerError,
    ModelUnavailableError,
    OutputTokenLimitExceeded,
)
from pydantic_ai.models import Model

from trip_quest.agent_runs import MAX_REQUESTS, run_agent
from trip_quest.auditor import AuditTask, AuditVerdict, auditor_agent, auditor_input, check_by_code, decide
from trip_quest.bus import HUB, MAX_ROUNDS, ORGANIZER, MessageBus
from trip_quest.feasibility import Screening, relaxation_options, screen
from trip_quest.ledger import LedgerError
from trip_quest.llm import ConfigurationError
from trip_quest.models import Narrative, PlannedTradeoff, Relaxable, Scenario, TripPlan
from trip_quest.planner import (
    PlanTask,
    Proposal,
    Round,
    choices_open,
    judge_proposal,
    planner_agent,
    planner_input,
    reasons_agent,
    revision_input,
)
from trip_quest.rules import check, money
from trip_quest.stage3 import settings_for
from trip_quest.travel_agent import (
    LEAST_ALTERNATIVES,
    WANTED_ALTERNATIVES,
    Alternative,
    Assignment,
    Option,
    QuestionTask,
    RevisionRequest,
    Veto,
    concession,
    destination_agent,
    destination_input,
    options_from,
    question_agent,
    question_input,
    ranking_agent,
    ranking_input,
    routing_agent,
    routing_input,
)
from trip_quest.world import World

AUDITOR, PLANNER = "auditor", "planner"
LOST_ANSWERS = (ModelServerError, ModelEmptyResponseError, ModelInvalidResponseError)
INTERRUPTIONS = (
    ModelQuotaExceededError,
    ModelRateLimitError,
    ModelUnavailableError,
    ModelConnectionError,
    ModelRequestTimeout,
    ModelRequestRejectedError,
    LedgerError,
    ConfigurationError,
)
"""Stopped from outside: money, the plan, the connection or the login. It says nothing about the agents."""
SECOND_TRIES = 1
"""An answer can run out of room, or get lost: a model that writes its answer next to a tool call may add nothing after
the tool replies, and the library reports that empty answer as a server error. Either way the call gets one more try,
saved and counted like any other. A used-up plan or a refused login is not tried again."""
USAGE = ("requests", "input_tokens", "output_tokens", "thinking_tokens", "model_seconds", "wall_seconds", "schema_retries")


@dataclass(frozen=True)
class Result:
    status: str
    """feasible, infeasible, or unresolved: no agreement in three rounds, and no proof that a plan is impossible."""
    plan: dict[str, Any] | None
    trace: list[dict[str, Any]] | None
    """None when nobody was there to talk to."""
    report: dict[str, Any] = field(default_factory=dict)


def _short(text: str, limit: int = 400) -> str:
    return text if len(text) <= limit else text[: limit - 3].rsplit(" ", 1)[0] + "..."


def _dump(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def official_plan(r: Round) -> TripPlan:
    """The planner's own words. A wish whose owner was left out of the field is named by the planner's own claim."""
    tradeoffs = []
    for t in r.proposal.narrative.tradeoffs:
        owners = {c.traveler_id for c in t.claims if c.kind == "has_wish"}
        person = t.traveler_id or (owners.pop() if len(owners) == 1 else None)
        tradeoffs.append(PlannedTradeoff(traveler_id=person, issue=t.issue, decision=t.decision, reason=t.reason))
    return r.plan.model_copy(update={"tradeoffs": tradeoffs})


def as_alternative(option: Option, r: Round, scenario: Scenario, world: World) -> Alternative:
    """Code says what is given up. Everything after that is the agent's own words."""
    plan = official_plan(r)
    tradeoffs = [concession(option, plan, scenario, world), *plan.tradeoffs]
    return Alternative(option, option.name(scenario, world), plan.model_copy(update={"tradeoffs": tradeoffs}))


def task_for(option: Option, scenario: Scenario, world: World) -> PlanTask:
    going = tuple(t.id for t in scenario.travelers if t.id not in option.leaves_out)
    relaxes: tuple[Relaxable, ...] = (option.relaxes,)
    return PlanTask(scenario, world, option.destination, going, relaxes)


class Flow:
    """What a run of any architecture needs: its calls on disk, one more try, and the bill."""

    def __init__(
        self,
        scenario: Scenario,
        world: World,
        folder: Path,
        connect: Callable[[str, str], Model],
        *,
        facts: dict[str, Any],
    ) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        self.scenario, self.world, self.folder, self.connect, self.facts = scenario, world, folder, connect, facts
        self.calls: list[tuple[str, Path]] = []
        self.report: dict[str, Any] = {"rounds": {}, "cut_answers": 0, "lost_answers": 0}
        (folder / "calls").mkdir()

    async def run(self) -> Result:
        try:
            status, plan = await self._decide()
        except BaseException as error:
            self.report["error"] = f"{type(error).__name__}: {error}"
            stopped = isinstance(error, (*INTERRUPTIONS, asyncio.CancelledError, KeyboardInterrupt))
            self._save("interrupted" if stopped else "failed", None)
            raise
        return self._save(status, plan)

    async def _decide(self) -> tuple[str, dict[str, Any] | None]:
        raise NotImplementedError

    def _trace(self) -> list[dict[str, Any]] | None:
        return None

    async def _ask[T](
        self,
        name: str,
        step: str,
        agent: Agent[Any, T],
        prompt: str,
        deps: Any,
        *,
        max_requests: int = MAX_REQUESTS,
        max_tokens: int | None = None,
    ) -> T:
        settings, facts = settings_for(name), self.facts | {"agent": name}
        if max_tokens:
            settings["max_tokens"] = max_tokens
        for tries_before in range(SECOND_TRIES + 1):
            call = f"{len(self.calls) + 1:02d}-{name}-{step}"
            folder = self.folder / "calls" / call
            folder.mkdir()
            self.calls.append((name, folder))
            model = self.connect(name, call)
            try:
                result = await run_agent(
                    agent, prompt, folder, model=model, settings=settings, facts=facts, deps=deps, max_requests=max_requests
                )
                return result.output
            except (OutputTokenLimitExceeded, *LOST_ANSWERS) as error:
                self.report["cut_answers" if isinstance(error, OutputTokenLimitExceeded) else "lost_answers"] += 1
                if tries_before == SECOND_TRIES:
                    raise
        raise AssertionError("unreachable")

    def _feasible(self, r: Round) -> dict[str, Any]:
        return official_plan(r).model_copy(
            update={"scenario_id": self.scenario.scenario_id, "status": "feasible", "relaxes": None}
        ).to_official()

    def _infeasible(self, screenings: list[Screening], passed: list[Alternative], question: str) -> dict[str, Any]:
        return {
            "scenario_id": self.scenario.scenario_id,
            "status": "infeasible",
            "violated_constraints": [v.message for s in screenings for v in s.violations],
            "question_for_human": question,
            "alternatives": [a.plan.to_official() for a in passed],
        }

    def _usage(self) -> dict[str, Any]:
        by_agent: dict[str, dict[str, float]] = defaultdict(lambda: dict.fromkeys(USAGE, 0))
        for name, folder in self.calls:
            if (folder / "usage.json").exists():
                used = json.loads((folder / "usage.json").read_text("utf-8"))
                for key in USAGE:
                    by_agent[name][key] = round(by_agent[name][key] + used.get(key, 0), 1)
        return {
            "usage": {key: round(sum(u[key] for u in by_agent.values()), 1) for key in USAGE},
            "usage_by_agent": dict(by_agent),
        }

    def _save(self, status: str, plan: dict[str, Any] | None) -> Result:
        self.report |= self._usage()
        trace = self._trace()
        if plan is not None:
            (self.folder / "trip_plan.json").write_bytes(_dump(plan))
        if trace is not None:
            (self.folder / "trace.json").write_bytes(_dump(trace))
        (self.folder / "result.json").write_bytes(_dump({"status": status, **self.report}))
        return Result(status, plan, trace, self.report)


class Team(Flow):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.bus = MessageBus(self.folder / "messages.jsonl")
        self.report |= {"vetoes": 0, "plan_changed_after_veto": False}

    def _trace(self) -> list[dict[str, Any]]:
        return self.bus.trace()

    async def _decide(self) -> tuple[str, dict[str, Any] | None]:
        screenings = self._screen_destinations()
        if any(s.open for s in screenings):
            return await self._plan_a_trip(screenings)
        return await self._offer_alternatives(screenings)

    def _screen_destinations(self) -> list[Screening]:
        names = ", ".join(self._place(d) for d in self.scenario.destinations_allowed)
        self.bus.send(HUB, AUDITOR, "propose", f"יעדים לבדיקה לפני שמזמינים משהו: {names}", round=1)
        screenings = screen(self.scenario, self.world)
        closed = [v.message for s in screenings for v in s.violations]
        still_open = ", ".join(self._place(s.destination) for s in screenings if s.open)
        body = {"open": [s.destination for s in screenings if s.open], "evidence": closed}
        summary = f"נפסלו: {'; '.join(closed)}. " if closed else ""
        summary += f"פתוחים: {still_open}" if still_open else "לא נשאר יעד שעומד בכל האילוצים"
        self.bus.send(AUDITOR, HUB, "veto" if closed else "approve", summary, round=1, body=body)
        return screenings

    async def _plan_a_trip(self, screenings: list[Screening]) -> tuple[str, dict[str, Any] | None]:
        choice = await self._ask(
            HUB,
            "destination",
            destination_agent(),
            destination_input(self.scenario, self.world, screenings),
            (self.scenario, screenings),
        )
        self.report["destinations_open"] = sum(s.open for s in screenings)
        agreed = await self._agree(PlanTask(self.scenario, self.world, choice.destination), choice)
        if agreed is None:
            self._give_up("אין הסכמה על תוכנית אחרי שלושה סבבים, ואין הוכחה שהטיול בלתי אפשרי. נדרשת בדיקה של אדם")
            return "unresolved", None
        summary = f"התוכנית מוכנה: {self._place(agreed.plan.destination)}. {self._describe(agreed)}"
        self.bus.send(HUB, ORGANIZER, "approve", summary, round=agreed.round)
        return "feasible", self._feasible(agreed)

    # --- one plan, up to three rounds --------------------------------------------------------------------------------

    async def _agree(self, task: PlanTask, assignment: Assignment, name: str = "") -> Round | None:
        prefix = f"{name}: " if name else ""
        summary = (
            f"{prefix or self._place(task.destination) + ': '}מסגרת לכל מה שאינו פעילויות: "
            f"{money(assignment.fixed_cost_cap)}. נימוק הסוכן: {assignment.reason}"
        )
        body = {**assignment.model_dump(), "destination": task.destination, "going": list(task.going)}
        self.bus.send(HUB, PLANNER, "propose", _short(summary), round=1, body=body)
        order, drafts = self._order(task, assignment, name), []
        last: Round | None = None
        request: RevisionRequest | None = None
        verdict: AuditVerdict | None = None
        for number in range(1, MAX_ROUNDS + 1):
            action = "revise" if last else "propose"
            proposal = await self._propose(task, order, last, verdict, request)
            last = judge_proposal(task, proposal, number)
            drafts.append(proposal.draft)
            self.report["rounds"][name or task.destination] = number
            self.report["plan_changed_after_veto"] |= any(d != drafts[0] for d in drafts)
            body = {"proposal": proposal.model_dump(mode="json", exclude_none=True), "choices": choices_open(task)}
            self.bus.send(PLANNER, HUB, action, _short(prefix + self._describe(last)), round=number, body=body)

            review = f"{prefix}לבדיקה: התוכנית ו-{len(proposal.narrative.tradeoffs)} נימוקים"
            self.bus.send(HUB, AUDITOR, action, review, round=number, body={"plan": last.plan.to_official()})
            verdict, broken = await self._audit(task, last)
            self._answer(prefix, verdict, number)
            if verdict.decision == "approve":
                return last
            if number == MAX_ROUNDS:
                return None
            veto = Veto(self.scenario, self.world, last.plan, proposal.narrative, verdict, number, broken)
            request = await self._ask(HUB, f"route-{number + 1}", routing_agent(), routing_input(veto), veto)
            what = "התוכנית" if request.change == "plan" else "הנימוקים"
            summary = f"{prefix}לתיקון: {what}. {request.request}"
            self.bus.send(HUB, PLANNER, "revise", _short(summary), round=number + 1, body=request.model_dump())
        raise AssertionError("unreachable")

    def _order(self, task: PlanTask, assignment: Assignment, name: str) -> str:
        """The travel agent's message, as the planner reads it."""
        lines = [
            f"- מסגרת לכרטיסים, לינה, מסמכים ותחבורה מקומית יחד: {money(assignment.fixed_cost_cap)}. "
            "היא מכוונת את התכנון ואינה כלל קשיח. המארגנת לא מכירה את המסגרת, ולכן אל תזכיר אותה בנימוקים.",
            f"- {assignment.brief}",
        ]
        if name:
            lines.append(f"- זו חלופה ({name}). הוויתור הזה כבר מוסבר למארגנת בנפרד, ואין צורך לכתוב עליו נימוק.")
        if "budget" in task.relaxes:
            lines.append(
                "- בחלופה הזו מותר לחרוג מתקציב הקבוצה, אבל כל שקל נוסף הוא חריגה שהמארגנת צריכה לאשר. "
                "שמור על התקרה האישית של כל מטייל אם אפשר."
            )
        return "# ההוראות של סוכן הנסיעות\n\n" + "\n".join(lines)

    async def _propose(
        self,
        task: PlanTask,
        order: str,
        last: Round | None,
        verdict: AuditVerdict | None,
        request: RevisionRequest | None,
    ) -> Proposal:
        task.quoted = None
        if last is None or verdict is None or request is None:
            return await self._ask(PLANNER, "round-1", planner_agent(), f"{planner_input(task)}\n\n{order}", task)
        only_words, step = request.change == "reasons", f"round-{last.round + 1}"
        problems = [e.message for e in verdict.evidence]
        prompt = revision_input(task, last, problems=problems, request=request.request, only_reasons=only_words)
        prompt = f"{prompt}\n\n{order}"
        if not only_words:
            return await self._ask(PLANNER, step, planner_agent(), prompt, task)
        task.keep = last.proposal.draft
        task.quoted = last.plan  # `what_if` can be asked right away
        narrative = await self._ask(PLANNER, step, reasons_agent(), prompt, task)
        return Proposal(draft=last.proposal.draft, narrative=narrative)

    async def _audit(self, task: PlanTask, proposed: Round) -> tuple[AuditVerdict, bool]:
        audit = AuditTask.of(
            self.scenario, self.world, [proposed.plan], [proposed.proposal.narrative], relaxes=task.relaxes
        )
        broken = bool(check(proposed.plan, self.scenario, self.world, relaxes=task.relaxes).hard)
        # A plan that breaks a rule will change, and its reasons with it, so reading them now would be wasted.
        review = None
        if not broken:
            review = await self._ask(AUDITOR, f"round-{proposed.round}", auditor_agent(), auditor_input(audit), audit)
        return decide(audit, check_by_code(audit), review), broken

    def _answer(self, prefix: str, verdict: AuditVerdict, number: int) -> None:
        if verdict.decision == "approve":
            notes = len(verdict.concerns)
            summary = "אין הפרות, והנימוקים מתאימים לעובדות" + (f". הערות: {notes}" if notes else "")
        else:
            self.report["vetoes"] += 1
            first, *more = [e.message for e in verdict.evidence]
            summary = _short(first) + (f" (ועוד {len(more)})" if more else "")
        self.bus.send(AUDITOR, HUB, verdict.decision, prefix + summary, round=number, body=verdict.model_dump())

    # --- a scenario with no solution ---------------------------------------------------------------------------------

    async def _offer_alternatives(self, screenings: list[Screening]) -> tuple[str, dict[str, Any] | None]:
        options = options_from(relaxation_options(self.scenario, self.world))
        self.report |= {"options_open": len(options), "alternatives_dropped": []}
        if len(options) < LEAST_ALTERNATIVES:
            self._give_up("אין פתרון, וויתור על אילוץ אחד לא פותח מספיק חלופות. נדרשת בדיקה של אדם")
            return "unresolved", None
        ranking = await self._ask(
            HUB,
            "alternatives",
            ranking_agent(),
            ranking_input(self.scenario, self.world, screenings, options),
            (self.scenario, options),
        )
        by_id, passed = {o.id: o for o in options}, []
        for offer in ranking.offers:
            if len(passed) == WANTED_ALTERNATIVES:
                break
            option = by_id[offer.option]
            name = option.name(self.scenario, self.world)
            agreed = await self._agree(task_for(option, self.scenario, self.world), offer, name)
            if agreed is None:
                self.report["alternatives_dropped"].append(name)
                continue
            passed.append(as_alternative(option, agreed, self.scenario, self.world))
        if len(passed) < LEAST_ALTERNATIVES:
            self._give_up(f"אין פתרון, ורק {len(passed)} חלופות עברו בדיקה. נדרשת בדיקה של אדם")
            return "unresolved", None
        question = await self._agree_on_question(passed)
        if question is None:
            return "unresolved", None
        plan = self._infeasible(screenings, passed, question)
        self._save_question(plan, passed)
        return "infeasible", plan

    async def _agree_on_question(self, passed: list[Alternative]) -> str | None:
        plans, rejected = [a.plan for a in passed], ""
        for number in range(1, MAX_ROUNDS + 1):
            task = QuestionTask(self.scenario, self.world, passed, rejected)
            answer = await self._ask(HUB, f"question-{number}", question_agent(), question_input(task), task)
            text, action = answer.question, "revise" if rejected else "propose"
            self.bus.send(HUB, AUDITOR, action, _short(f"שאלה למארגנת, לבדיקה: {text}"), round=number)
            nothing_else = [Narrative(tradeoffs=[], wishes=[]) for _ in plans]
            audit = AuditTask.of(self.scenario, self.world, plans, nothing_else, question=text)
            review = await self._ask(AUDITOR, f"question-{number}", auditor_agent(), auditor_input(audit), audit)
            verdict = decide(audit, [], review)
            self._answer("השאלה: ", verdict, number)
            if verdict.decision == "approve":
                self.bus.send(HUB, ORGANIZER, "escalate", text, round=number)
                return text
            rejected = "\n".join([text, *(f"- {e.message}" for e in verdict.evidence)])
        self._give_up("החלופות אושרו, אבל לא נמצא ניסוח נכון לשאלה בשלושה סבבים. נדרשת בדיקה של אדם")
        return None

    def _save_question(self, plan: dict[str, Any], passed: list[Alternative]) -> None:
        """What an answer has to refer to, so a later run can go on from exactly this state."""
        self.report["open_question"] = {
            "scenario_id": self.scenario.scenario_id,
            "question": plan["question_for_human"],
            "alternatives": [
                {"n": n, "name": a.name, "relaxes": a.option.relaxes, "plan": a.plan.to_official()}
                for n, a in enumerate(passed, 1)
            ],
        }

    # --- small parts -------------------------------------------------------------------------------------------------

    def _place(self, destination: str) -> str:
        return self.world.rules.destinations[destination].name

    def _describe(self, r: Round) -> str:
        hotels = ", ".join(self.world.hotels[s.hotel_id].name for s in r.plan.lodging)
        tickets = ", ".join(t.transport_id for t in r.plan.transport)
        visits = sum(len(day.items) for day in r.plan.days)
        return f"{tickets}. {hotels}. {visits} פעילויות. {money(r.plan.budget.total)}"

    def _give_up(self, summary: str) -> None:
        self.bus.send(HUB, ORGANIZER, "escalate", summary, round=MAX_ROUNDS)

    def _save(self, status: str, plan: dict[str, Any] | None) -> Result:
        if question := self.report.pop("open_question", None):
            data = _dump(question)
            (self.folder / "open_question.json").write_bytes(data)
            self.report["open_question_sha256"] = hashlib.sha256(data).hexdigest()
        return super()._save(status, plan)
