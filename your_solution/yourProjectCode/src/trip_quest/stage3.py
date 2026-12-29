"""Runs each agent on its own, on the inputs that evaluation/PROTOCOL.md fixed in advance."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pydantic_ai.models import Model
from pydantic_ai.settings import ModelSettings

from trip_quest.agent_runs import run_agent
from trip_quest.auditor import AuditTask, Review, auditor_agent, auditor_input, check_by_code, decide
from trip_quest.baseline import PACKAGE
from trip_quest.cases import CASES, Case, change_scenario, change_world, load_case
from trip_quest.claims import check_narrative
from trip_quest.config import EVALUATION
from trip_quest.metrics import quality, wishes
from trip_quest.planner import (
    PlanTask,
    Proposal,
    Round,
    choices_open,
    judge_proposal,
    planner_facts,
    propose_until_legal,
    proposals_differ,
)
from trip_quest.world import World, load_scenario

AGENT_RUNS = EVALUATION / "agent_runs"
AGENT_LOCK = EVALUATION / "AGENT_PROMPTS.sha256"
PROMPTS = Path(__file__).parent / "prompts"
MAX_TOKENS = {"travel_agent": 16_000, "auditor": 16_000, "planner": 48_000, "solo": 48_000}
"""The single agent has 32K and never reached it. The planner did, twice in a row, when it was part of the team."""


def settings_for(agent: str) -> dict[str, Any]:
    return {
        "max_tokens": MAX_TOKENS[agent],
        "anthropic_effort": "medium",
        "anthropic_thinking": {"type": "adaptive", "display": "summarized"},
    }


class PromptNotLocked(RuntimeError):
    pass


def prompt_sha256(agent: str) -> str:
    return hashlib.sha256((PROMPTS / f"{agent}.md").read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def require_locked_prompt(agent: str, test: str) -> None:
    """Practice is free. The exam runs only with the prompt that was locked for it."""
    if test.startswith("practice"):
        return
    locked = AGENT_LOCK.read_text("utf-8").splitlines() if AGENT_LOCK.exists() else []
    if f"{prompt_sha256(agent)}  {agent}" not in locked:
        raise PromptNotLocked(f"Lock the {agent} prompt in {AGENT_LOCK.name} before running {test}.")


def _write(folder: Path, name: str, value: Any) -> None:
    folder.mkdir(exist_ok=True)
    (folder / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", "utf-8", newline="\n")


# --- auditor -------------------------------------------------------------------------------------------------------


def auditor_task(case: Case) -> AuditTask:
    return AuditTask.of(case.scenario, case.world, [case.plan], [case.narrative], relaxes=case.relaxes)


async def run_auditor_case(
    name: str, folder: Path, *, model: Model, settings: ModelSettings, facts: dict[str, Any]
) -> None:
    task = auditor_task(load_case(name))
    result = await run_agent(
        auditor_agent(), auditor_input(task), folder, model=model, settings=settings, facts=facts, deps=task
    )
    verdict = decide(task, check_by_code(task), result.output)
    _write(folder / "derived", "verdict.json", verdict.model_dump(mode="json"))


def score_auditor(name: str, folder: Path, answers: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Compares the saved review with the answers, one tradeoff at a time. The reasons are read separately."""
    task = auditor_task(load_case(name))
    review = Review.model_validate_json((folder / "output.json").read_text("utf-8"))
    vetoed: set[int] = set()
    other = []
    for finding in review.findings:
        if finding.status == "contradicted":
            place = re.search(r"פשרה (\d+),", task.sentences[finding.n - 1].place)
            vetoed.add(int(place[1])) if place else other.append(finding.n)
    false = {a["tradeoff"] for a in answers if not a["true"]}
    usage = json.loads((folder / "usage.json").read_text("utf-8"))
    return {
        "caught": sorted(false & vetoed),
        "missed": sorted(false - vetoed),
        "wrongly_rejected": sorted(vetoed - false),
        "other_vetoes": other,
        **usage,
    }


# --- planner -------------------------------------------------------------------------------------------------------


def planner_tests() -> dict[str, dict[str, Any]]:
    raw = json.loads((EVALUATION / "planner_tests.json").read_text("utf-8"))
    return {t["name"]: t for group in raw.values() for t in group}


def planner_task(name: str) -> PlanTask:
    test = planner_tests()[name]
    scenario = load_scenario(PACKAGE / "scenarios" / f"{test['scenario']}.json")
    scenario = change_scenario(scenario, test.get("changes", {}))
    world = change_world(World.load(PACKAGE / "data"), test.get("world_changes", {}))
    absent = test.get("leaves_out", [])
    going = tuple(t.id for t in scenario.travelers if t.id not in absent)
    return PlanTask(scenario, world, test["destination"], going, tuple(test.get("relaxes", ())))


def _round_report(task: PlanTask, r: Round) -> dict[str, Any]:
    notes = [v for v in check_narrative(r.proposal.narrative, r.plan, task.scenario, task.world) if v.severity != "hard"]
    return {
        "round": r.round,
        "violations": [{"code": v.code, "owner": v.owner, "message": v.message} for v in r.violations],
        "notes": [v.message for v in notes],
        "tradeoffs": len(r.proposal.narrative.tradeoffs),
        "claims": sum(len(t.claims) for t in r.proposal.narrative.tradeoffs),
        "total": r.plan.budget.total,
    }


async def run_planner_test(
    name: str, folder: Path, *, model: Model, settings: ModelSettings, facts: dict[str, Any]
) -> list[Round]:
    task = planner_task(name)
    rounds = await propose_until_legal(task, folder, model=model, settings=settings, facts=facts)
    last, derived = rounds[-1], folder / "derived"
    spoken = [t.model_dump(mode="json", exclude={"claims"}) for t in last.proposal.narrative.tradeoffs]
    plan = last.plan.to_official() | {"tradeoffs": spoken}
    final = type(last.plan).model_validate(plan)
    _write(derived, "plan.json", final.to_official())
    _write(
        derived,
        "report.json",
        {
            "legal": not last.violations,
            "rounds": [_round_report(task, r) for r in rounds],
            "plan_changed_after_veto": proposals_differ(rounds),
            "choices_open": choices_open(task),
            "wishes": wishes(final, task.scenario, task.world),
            "quality": quality(final, task.scenario, task.world),
        },
    )
    return rounds


def recheck_planner(name: str, folder: Path) -> list[dict[str, Any]]:
    """What today's code says about the proposals of a saved run. Reads only, and calls no model."""
    task, reports = planner_task(name), []
    for number, saved in enumerate(sorted(folder.glob("round-*/output.json")), start=1):
        proposal = Proposal.model_validate_json(saved.read_text("utf-8"))
        reports.append(_round_report(task, judge_proposal(task, proposal, number)))
    return reports


# --- the submitted files ---------------------------------------------------------------------------------------------


def _read(path: Path) -> Any:
    return json.loads(path.read_text("utf-8"))


def official_test(agent: str) -> str:
    """The first exam input. Its run 01 is the submitted output, whatever it looks like."""
    if agent == "auditor":
        return min(p.stem for p in CASES.glob("test-*.json"))
    return next(name for name in planner_tests() if not name.startswith("practice"))


def official_files(agent: str) -> tuple[Any, Any]:
    """test_input.json and test_output.json, taken from the saved run and never written by hand."""
    test = official_test(agent)
    run = AGENT_RUNS / agent / test / "run-01"
    if agent == "auditor":
        task = auditor_task(load_case(test))
        given = {"facts": task.facts, "sentences": [s._asdict() for s in task.sentences]}
        return given, {"review": _read(run / "output.json"), "verdict": _read(run / "derived" / "verdict.json")}
    plan_task = planner_task(test)
    reports = _read(run / "derived" / "report.json")["rounds"]
    rounds = [
        {"round": r["round"], "proposal": _read(run / f"round-{r['round']}" / "output.json"), "violations": r["violations"]}
        for r in reports
    ]
    return {"destination": plan_task.destination, "facts": planner_facts(plan_task)}, {"rounds": rounds}


def publish(agent: str, folder: Path) -> None:
    folder.mkdir(exist_ok=True)
    for name, value in zip(("test_input.json", "test_output.json"), official_files(agent), strict=True):
        _write(folder, name, value)
