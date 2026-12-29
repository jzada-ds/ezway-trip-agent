"""Command line entry point."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

from pydantic_ai import UnexpectedModelBehavior
from pydantic_ai.models import Model

from trip_quest import batch
from trip_quest import decision as decisions
from trip_quest.agent_runs import run_agent
from trip_quest.analysis import analyze_runs, save_reports
from trip_quest.answers import code_sha256, publish_answer
from trip_quest.baseline import PACKAGE, RUNS, SOLUTION, TEMPLATE, _write_json, allocate_run, execute_run, render_prompt
from trip_quest.config import BUDGET_ALERT, BUDGET_CAP, CLAUDE_CONFIG_DIR, EVALUATION, LEDGER, PROJECT
from trip_quest.judge import EFFORT as JUDGE_EFFORT
from trip_quest.judge import MAX_TOKENS as JUDGE_MAX_TOKENS
from trip_quest.judge import PASSES, judge_agent, material_text
from trip_quest.ledger import USD, BudgetLedger, LedgerMissing
from trip_quest.llm import ConfigurationError, connect, require_key
from trip_quest.measure import arms_texts, baseline_texts, comparison_texts, planner_texts, shuffled
from trip_quest.orchestrator import INTERRUPTIONS
from trip_quest.pages import group_message, render, traveler_page
from trip_quest.slots import slot
from trip_quest.stage3 import (
    AGENT_RUNS,
    PromptNotLocked,
    prompt_sha256,
    publish,
    require_locked_prompt,
    run_auditor_case,
    run_planner_test,
    settings_for,
)
from trip_quest.world import World, load_scenario

PROTOCOL = RUNS / "PROTOCOL.md"
RECORDED_ANSWERS = EVALUATION / "team_runs" / "claude-sonnet-5-6"
"""The runs that the published answers came from."""
DECISIONS = PROJECT / "decisions"
PAGES = PROJECT / "pages"
OUTPUTS = SOLUTION / "outputs"
BASELINE_MAX_TOKENS = 32_000
BASELINE_EFFORT = "medium"
"""The models' own default, named explicitly so every run and every later comparison uses the same one."""
BASELINE_SETTINGS = {
    "max_tokens": BASELINE_MAX_TOKENS,
    "anthropic_effort": BASELINE_EFFORT,
    "anthropic_thinking": {"type": "adaptive", "display": "summarized"},
}


class Refused(Exception):
    """Something has to be settled before a request may be sent."""


def _open_ledger(max_cost: float | None = None) -> BudgetLedger:
    """`max_cost` is the most this one command may add, in dollars. The cap of the whole project still holds."""
    try:
        ledger = BudgetLedger.open(LEDGER, cap=BUDGET_CAP, alert=BUDGET_ALERT)
    except LedgerMissing as error:
        raise Refused(f"{error} Start one with: trip-quest budget init") from error
    if max_cost is not None:
        ledger.cap = min(BUDGET_CAP, ledger.committed() + int(max_cost * USD))
    return ledger


def template_sha256() -> str:
    return hashlib.sha256(TEMPLATE.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def _check_protocol() -> None:
    if not PROTOCOL.is_file():
        raise Refused(f"Lock the prompt and protocol in {PROTOCOL} before the first run.")
    if template_sha256() not in PROTOCOL.read_text("utf-8"):
        raise Refused("The baseline prompt has changed since the protocol was locked.")


def _budget(args: argparse.Namespace) -> None:
    if args.action == "init":
        BudgetLedger.create(LEDGER, cap=BUDGET_CAP, alert=BUDGET_ALERT)
    ledger = _open_ledger()
    if args.action == "ack-alert":
        ledger.acknowledge_alert()
    committed = ledger.committed()
    events = [json.loads(line) for line in LEDGER.read_text("utf-8").splitlines()]
    plan = [e for e in events if e["event"] == "subscription"]
    print(f"API spending: ${committed / USD:.4f} of ${BUDGET_CAP / USD:.2f}")
    print(f"Plan usage, API equivalent: ${sum(e['api_equivalent'] or 0 for e in plan) / USD:.4f} in {len(plan)} requests")


def _baseline(args: argparse.Namespace) -> None:
    ledger = _open_ledger()
    _check_protocol()
    for _ in range(args.repeats):
        for scenario in args.scenarios:
            prompt = render_prompt(scenario)
            run_id = f"baseline/{args.model}/{scenario}"
            model = connect(
                args.model, billing=args.billing, ledger=ledger, run_id=run_id, claude_config_dir=CLAUDE_CONFIG_DIR
            )
            run_dir = allocate_run(RUNS, args.model, scenario)
            facts = {
                "scenario": scenario,
                "model": args.model,
                "billing": args.billing,
                "template_sha256": template_sha256(),
            }
            response = asyncio.run(execute_run(model, prompt, run_dir, settings=BASELINE_SETTINGS, facts=facts))
            print(
                f"{run_dir.relative_to(RUNS).as_posix()}: {response.finish_reason}, model {response.model_name}, "
                f"{response.usage.input_tokens} in, {response.usage.output_tokens} out",
                flush=True,
            )


def _analyze(args: argparse.Namespace) -> None:
    reports = analyze_runs(RUNS)
    save_reports(RUNS, reports)
    print(f"{len(reports)} runs analyzed, {sum(bool(r['official_failures']) for r in reports.values())} with hard failures")


def _judge(args: argparse.Namespace) -> None:
    """Both judges read every text of one group. Finished readings are kept, so a stopped batch can go on."""
    ledger, root = _open_ledger(args.max_cost), EVALUATION / "judgements" / args.batch
    sources = {"single-agent": baseline_texts, "planner": planner_texts, "comparison": comparison_texts, "arms": arms_texts}
    texts = shuffled(sources[args.source](args.model), seed=args.batch)
    settings = {"max_tokens": JUDGE_MAX_TOKENS, "anthropic_effort": JUDGE_EFFORT}
    waiting = [(judge, label) for judge in args.judges for label in texts]
    stopped: list[BaseException] = []

    async def read(judge: str, label: str) -> None:
        if any((root / judge / label).glob("run-*/output.json")):
            return
        text, folder = texts[label], allocate_run(root, judge, label)
        model = connect(
            judge,
            billing=args.billing,
            ledger=ledger,
            run_id=f"judge/{args.batch}/{judge}/{label}",
            claude_config_dir=CLAUDE_CONFIG_DIR,
        )
        facts, prompt = {"text": label, "model": judge, "billing": args.billing}, material_text(text.material)
        try:
            result = await run_agent(
                judge_agent(), prompt, folder, model=model, settings=settings, facts=facts, deps=text.material
            )
        except UnexpectedModelBehavior as error:
            # Kept as a failed run. The same command tries this text again, in a new folder.
            print(f"{judge} {label}: failed, {error}", flush=True)
            return
        # How many were suspected is not printed: whoever does the second reading may be watching.
        print(f"{judge} {label}: {len(result.output.verdicts)} sentences read", flush=True)

    async def worker() -> None:
        while waiting and not stopped:
            async with slot(batch.SLOTS, batch.MOST_AT_ONCE):
                if waiting and not stopped:
                    try:
                        await read(*waiting.pop(0))
                    except INTERRUPTIONS as error:
                        stopped.append(error)

    async def everyone() -> None:
        await asyncio.gather(*(worker() for _ in range(args.parallel)))

    asyncio.run(everyone())
    if stopped:
        raise Refused(f"Stopped: {stopped[0]}\nWhat was read is saved. Run the same command to go on.")


def _agent(args: argparse.Namespace) -> None:
    """One agent on its own, on inputs that were fixed in advance."""
    ledger, run = _open_ledger(), {"auditor": run_auditor_case, "planner": run_planner_test}[args.agent]
    for _ in range(args.repeats):
        for test in args.tests:
            try:
                require_locked_prompt(args.agent, test)
            except PromptNotLocked as error:
                raise Refused(str(error)) from error
            folder = allocate_run(AGENT_RUNS, args.agent, test)
            run_id = f"stage3/{args.agent}/{test}/{folder.name}"
            model = connect(
                args.model, billing=args.billing, ledger=ledger, run_id=run_id, claude_config_dir=CLAUDE_CONFIG_DIR
            )
            facts = {
                "agent": args.agent,
                "test": test,
                "model": args.model,
                "billing": args.billing,
                "prompt_sha256": prompt_sha256(args.agent),
            }
            try:
                asyncio.run(run(test, folder, model=model, settings=settings_for(args.agent), facts=facts))
                print(f"{args.agent}/{test}/{folder.name}: done", flush=True)
            except UnexpectedModelBehavior as error:
                # The agent failed. That is a result: it is saved, and the other runs go on.
                print(f"{args.agent}/{test}/{folder.name}: failed, {error}", flush=True)


def all_scenarios(folder: Path) -> list[str]:
    return sorted(p.stem for p in folder.glob("*.json") if "scenario_id" in json.loads(p.read_text("utf-8")))


def _run(args: argparse.Namespace) -> None:
    """From a scenario to an answer, with any of the three architectures."""
    ledger = _open_ledger(args.max_cost)
    if args.billing == "api":
        require_key()
    if args.publish and args.arms != ["team"]:
        raise Refused("Only the team's answers can be published.")
    if "single" in args.arms:
        _check_protocol()
    root = batch.EVERYDAY
    if args.record:
        root = batch.RECORDED
        if not batch.LOCK.exists() or batch.LOCK.read_text("utf-8").strip() != code_sha256():
            raise Refused(f"Lock the code and the prompts in {batch.LOCK.name} before a recorded run.")
    series = batch.Batch(
        model=args.model,
        billing=args.billing,
        ledger=ledger,
        root=root / args.folder.name,
        single_settings=BASELINE_SETTINGS,
        single_facts={"template_sha256": template_sha256()},
        after=(lambda result, raw: publish_answer(result, raw, OUTPUTS)) if args.publish else (lambda result, raw: None),
    )
    names = args.scenarios or all_scenarios(args.folder)
    jobs = [batch.Job(arm, name, args.folder / f"{name}.json") for name in names for arm in args.arms]
    todo = series.owed(jobs, args.repeats) if args.record else [job for _ in range(args.repeats) for job in jobs]
    asyncio.run(series.run(todo, args.parallel))
    if series.interrupted:
        what = "Run the same command to go on." if not args.record else "Run the same command to go on from here."
        raise Refused(f"Stopped: {series.interrupted}\n{what}")
    if series.failed:
        raise Refused(f"No answer from: {', '.join(series.failed)}")


def _connector(args: argparse.Namespace, ledger: BudgetLedger, name: str) -> Callable[[str, str], Model]:
    if args.billing == "api":
        require_key()

    def model_for(agent: str, call: str) -> Model:
        return batch.connect(args.model, agent=agent, billing=args.billing, ledger=ledger, run_id=f"decisions/{name}/{call}")

    return model_for


def _in_turn[T](work: Coroutine[Any, Any, T]) -> T:
    """Counted with every other run, so there are never more than three at once."""

    async def wait_and_do() -> T:
        async with slot(batch.SLOTS, batch.MOST_AT_ONCE):
            return await work

    return asyncio.run(wait_and_do())


def _answer(args: argparse.Namespace) -> None:
    """The organizer's answer to the open question. Words are translated, shown back, and planned only when confirmed."""
    if args.after:
        question, raw = args.after / "plan" / "open_question.json", args.after / "scenario.json"
    else:
        question = RECORDED_ANSWERS / args.scenario / "run-01" / "open_question.json"
        raw = PACKAGE / "scenarios" / f"{args.scenario}.json"
    if not question.exists():
        raise Refused(f"No open question for {args.scenario}.")
    question, raw = json.loads(question.read_text("utf-8")), json.loads(raw.read_text("utf-8"))
    world = World.load(PACKAGE / "data")
    if args.choose is not None:
        try:
            decision = decisions.choose(question, args.choose, raw, world)
        except ValueError as error:
            raise Refused(str(error)) from error
        folder = allocate_run(DECISIONS, args.scenario, "choice")
        decision.save(folder, answer=str(args.choose), question=question)
        _show_decision(decision, folder)
        return
    if not (args.billing and args.model):
        raise Refused("This needs a model: give --billing and --model.")
    ledger = _open_ledger(args.max_cost)
    facts = {"model": args.model, "billing": args.billing, "code_sha256": code_sha256()}
    if args.text is not None:
        folder = allocate_run(DECISIONS, args.scenario, "words")
        connect_to = _connector(args, ledger, f"{args.scenario}/{folder.name}")
        reading = _in_turn(decisions.read_answer(args.text, question, raw, folder / "reading", connect_to, facts=facts))
        shown = decisions.describe(reading.changes, raw)
        understood = {"answer": args.text, "shown": shown, "question": question, "before": raw}
        _write_json(folder / "understood.json", understood | reading.model_dump(mode="json", exclude_none=True))
        print("\n".join(["כך הבנתי:", *(f"- {line}" for line in shown or ["שום שינוי"])]))
        print("\n".join(["נשאר כמו שהיה:", *(f"- {line}" for line in decisions.kept(reading.changes, raw))]))
        if reading.not_covered:
            print(f"ביקשת גם, ולא נרשם כשינוי: {reading.not_covered}")
        if reading.changes:
            print(f'\nNothing is planned yet. If this is right: trip-quest answer {args.scenario} --confirm "{folder}" ...')
        return
    folder = args.confirm
    understood = json.loads((folder / "understood.json").read_text("utf-8"))
    if (folder / "decision.json").exists() or (folder / "plan").exists():
        raise Refused("This answer was already confirmed. Give a new one to try again.")
    if not understood["changes"]:
        raise Refused("There is nothing to confirm in this answer.")
    changes = [decisions.Change.model_validate(c) for c in understood["changes"]]
    connect_to = _connector(args, ledger, f"{args.scenario}/{folder.name}")
    decision = _in_turn(
        decisions.plan_after(changes, understood["before"], world, folder / "plan", connect_to, facts=facts)
    )
    decision.save(
        folder, answer=understood["answer"], question=understood["question"], not_covered=understood["not_covered"]
    )
    _show_decision(decision, folder)


def _pages(args: argparse.Namespace) -> None:
    """A page per traveler for answers that were published. No model is asked anything."""
    world = World.load(PACKAGE / "data")
    for name in args.scenarios:
        run = RECORDED_ANSWERS / name / "run-01"
        plan = json.loads((run / "trip_plan.json").read_text("utf-8"))
        if plan["status"] != "feasible":
            raise Refused(f"{name} has no plan yet, only an open question.")
        if plan != json.loads((OUTPUTS / f"trip_plan_{name}.json").read_text("utf-8")):
            raise Refused(f"The published plan of {name} did not come from {run}.")
        scenario = load_scenario(PACKAGE / "scenarios" / f"{name}.json")
        messages = [json.loads(line) for line in (run / "messages.jsonl").read_text("utf-8").splitlines()]
        folder = PAGES / name
        folder.mkdir(parents=True, exist_ok=True)
        texts = {t: render(traveler_page(t, plan, scenario, world, messages)) for t in plan["traveler_ids"]}
        for title, text in (texts | {"group": group_message(plan, scenario, world)}).items():
            (folder / f"{title}.md").write_text(text, "utf-8", newline="\n")
        print(f"{name}: {len(texts)} pages and a group message in {folder}")


def _show_decision(decision: decisions.Decision, folder: Path) -> None:
    print(f"{decision.status}. Saved in {folder}")
    for line in [*decision.conditions, *decision.problems]:
        print(f"- {line}")
    if decision.plan and decision.plan.get("question_for_human"):
        print(decision.plan["question_for_human"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="trip-quest")
    commands = parser.add_subparsers(required=True)

    budget = commands.add_parser("budget", help="show or start the spending ledger")
    budget.add_argument("action", choices=["init", "show", "ack-alert"])
    budget.set_defaults(run=_budget)

    baseline = commands.add_parser("baseline", help="run the stage 1 single agent and save its raw answers")
    baseline.add_argument("--billing", choices=["subscription", "api"], required=True)
    baseline.add_argument("--model", required=True)
    baseline.add_argument("--scenarios", nargs="+", required=True)
    baseline.add_argument("--repeats", type=int, default=1)
    baseline.set_defaults(run=_baseline)

    analyze = commands.add_parser("analyze", help="check the saved answers with the official validator")
    analyze.set_defaults(run=_analyze)

    judge = commands.add_parser("judge", help="have the judges read the explanations of saved answers")
    judge.add_argument("--billing", choices=["subscription", "api"], required=True)
    judge.add_argument("--model", required=True, help="whose answers to read")
    judge.add_argument("--source", choices=["single-agent", "planner", "comparison", "arms"], default="single-agent")
    judge.add_argument("--batch", required=True, help="folder name, and the seed of the order")
    judge.add_argument("--judges", nargs="+", default=list(PASSES))
    judge.add_argument("--parallel", type=int, choices=[1, 2, 3], default=1)
    judge.add_argument("--max-cost", type=float, help="the most this command may spend on the API, in dollars")
    judge.set_defaults(run=_judge)

    agent = commands.add_parser("agent", help="run one agent alone on a fixed test input")
    agent.add_argument("agent", choices=["auditor", "planner"])
    agent.add_argument("tests", nargs="+")
    agent.add_argument("--billing", choices=["subscription", "api"], required=True)
    agent.add_argument("--model", required=True)
    agent.add_argument("--repeats", type=int, default=1)
    agent.set_defaults(run=_agent)

    team = commands.add_parser("run", help="plan trips, with the whole team unless told otherwise")
    team.add_argument("--billing", choices=["subscription", "api"], required=True)
    team.add_argument("--model", required=True)
    team.add_argument("--scenarios", nargs="+", help="all of them when left out")
    team.add_argument("--folder", type=Path, default=PACKAGE / "scenarios")
    team.add_argument("--repeats", type=int, default=1)
    team.add_argument("--publish", action="store_true", help="write the official files to outputs/")
    team.add_argument("--record", action="store_true", help="keep the run as evidence. Needs locked code")
    team.add_argument("--arms", nargs="+", choices=batch.ARMS, default=["team"], help="which architecture")
    team.add_argument("--parallel", type=int, choices=[1, 2, 3], default=1, help="runs at the same time")
    team.add_argument("--max-cost", type=float, help="the most this command may spend on the API, in dollars")
    team.set_defaults(run=_run)

    answer = commands.add_parser("answer", help="answer the open question of a trip that has no plan")
    answer.add_argument("scenario")
    how = answer.add_mutually_exclusive_group(required=True)
    how.add_argument("--choose", type=int, help="the number of an alternative. Needs no model")
    how.add_argument("--text", help="an answer in your own words. It is shown back to you before anything is planned")
    how.add_argument("--confirm", type=Path, help="the folder of an answer that was understood correctly")
    answer.add_argument("--after", type=Path, help="answer the question that an earlier decision ended with")
    answer.add_argument("--billing", choices=["subscription", "api"])
    answer.add_argument("--model")
    answer.add_argument("--max-cost", type=float, help="the most this command may spend on the API, in dollars")
    answer.set_defaults(run=_answer)

    pages = commands.add_parser("pages", help="write a page for each traveler of a published plan")
    pages.add_argument("scenarios", nargs="+")
    pages.set_defaults(run=_pages)

    publish_files = commands.add_parser("publish", help="copy an agent's first exam run to its stage 3 folder")
    publish_files.add_argument("agent", choices=["auditor", "planner"])
    publish_files.set_defaults(run=lambda args: publish(args.agent, SOLUTION / "stage3-agents" / args.agent))

    args = parser.parse_args(argv)
    try:
        args.run(args)
    except (Refused, ConfigurationError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0
