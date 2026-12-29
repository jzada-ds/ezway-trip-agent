"""Runs any of the three architectures, several at a time, and goes on from where a stopped series was.

A run that failed is a result: it is kept, counted and never replaced. A run that was interrupted from outside (no money,
no plan left, no connection) says nothing about the architecture: it is kept, marked, and the series still owes one.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic_ai.exceptions import UnexpectedModelBehavior, UsageLimitExceeded

from trip_quest import llm
from trip_quest.answers import code_sha256, official_verdict
from trip_quest.baseline import PACKAGE, allocate_run, execute_run, render_prompt
from trip_quest.config import CLAUDE_CONFIG_DIR, EVALUATION, RUNS_DIR
from trip_quest.ledger import BudgetLedger
from trip_quest.metrics import usage_of_response
from trip_quest.orchestrator import INTERRUPTIONS, LOST_ANSWERS, Result, Team
from trip_quest.slots import slot
from trip_quest.solo import Solo
from trip_quest.world import World, load_scenario

ARMS = ("single", "solo", "team")
"""One agent and one call. One agent with the team's tools and checks. The team."""
MOST_AT_ONCE = 3
EVERYDAY = RUNS_DIR
"""Not in git."""
RECORDED = EVALUATION / "comparison"
LOCK = EVALUATION / "COMPARISON.sha256"
SLOTS = RUNS_DIR / "slots"


def connect(model: str, *, agent: str, billing: str, ledger: BudgetLedger, run_id: str):
    return llm.connect(model, billing=billing, ledger=ledger, run_id=run_id, claude_config_dir=CLAUDE_CONFIG_DIR)


@dataclass(frozen=True)
class Job:
    arm: str
    scenario: str
    source: Path


@dataclass
class Batch:
    model: str
    billing: str
    ledger: BudgetLedger
    root: Path
    single_settings: dict[str, Any]
    single_facts: dict[str, Any]
    after: Callable[[Result, dict[str, Any]], None] = lambda result, raw: None

    def __post_init__(self) -> None:
        self.world = World.load(PACKAGE / "data")
        self.failed: list[str] = []
        self.interrupted = ""

    # --- which runs are still owed -------------------------------------------------------------------------------------

    def owed(self, jobs: Sequence[Job], repeats: int) -> list[Job]:
        """One of each before the second of any, so a series that stops early is still balanced."""
        done = {job: self._finished(job) for job in jobs}
        return [job for n in range(repeats) for job in jobs if n >= done[job]]

    def _finished(self, job: Job) -> int:
        saved = (self.root / job.arm / self.model / job.scenario).glob("run-*/result.json")
        return sum(json.loads(p.read_text("utf-8"))["status"] != "interrupted" for p in saved)

    # --- running them --------------------------------------------------------------------------------------------------

    async def run(self, jobs: Sequence[Job], parallel: int) -> None:
        waiting = list(jobs)

        async def worker() -> None:
            while waiting and not self.interrupted:
                async with slot(SLOTS, MOST_AT_ONCE):
                    if waiting and not self.interrupted:
                        await self._one(waiting.pop(0))

        await asyncio.gather(*(worker() for _ in range(min(parallel, MOST_AT_ONCE))))

    async def _one(self, job: Job) -> None:
        folder = allocate_run(self.root / job.arm, self.model, job.scenario)
        shown = f"{job.arm}/{self.model}/{job.scenario}/{folder.name}"
        try:
            line, good = await (self._single if job.arm == "single" else self._flow)(job, folder, shown)
        except INTERRUPTIONS as error:
            self.interrupted = f"{type(error).__name__}: {error}"
            line, good = f"interrupted, {self.interrupted}", True
        except (UnexpectedModelBehavior, UsageLimitExceeded, *LOST_ANSWERS) as error:
            line, good = f"failed, {error}", False
        print(f"{shown}: {line}", flush=True)
        if not good:
            self.failed.append(shown)

    def _facts(self, job: Job) -> dict[str, Any]:
        facts = {"arm": job.arm, "scenario": job.scenario, "model": self.model, "billing": self.billing}
        return facts | {"code_sha256": code_sha256()}

    async def _single(self, job: Job, folder: Path, shown: str) -> tuple[str, bool]:
        model = connect(self.model, agent="single", billing=self.billing, ledger=self.ledger, run_id=shown)
        status, usage = "failed", None
        try:
            response = await execute_run(
                model,
                render_prompt(job.scenario, job.source),
                folder,
                settings=self.single_settings,
                facts=self._facts(job) | self.single_facts,
            )
            status, usage = "answered", usage_of_response(json.loads((folder / "response_raw.json").read_text("utf-8")))
        except (*INTERRUPTIONS, asyncio.CancelledError, KeyboardInterrupt):
            status = "interrupted"
            raise
        finally:
            _write(folder / "result.json", {"status": status, "usage": usage})
        return f"answered, {response.usage.output_tokens:,} tokens out", True

    async def _flow(self, job: Job, folder: Path, shown: str) -> tuple[str, bool]:
        def model_for(agent: str, call: str):
            return connect(self.model, agent=agent, billing=self.billing, ledger=self.ledger, run_id=f"{shown}/{call}")

        flow = {"solo": Solo, "team": Team}[job.arm]
        result = await flow(load_scenario(job.source), self.world, folder, model_for, facts=self._facts(job)).run()
        raw = json.loads(job.source.read_text("utf-8"))
        verdict = official_verdict(result, raw)
        _write(folder / "official.json", verdict)
        used, rounds = result.report["usage"], result.report["rounds"]
        if not verdict["failures"]:
            self.after(result, raw)
        line = (
            f"{result.status}, rounds {rounds}, {len(verdict['failures'])} official failures, "
            f"{used['output_tokens']:,} tokens out, {used['model_seconds']} s"
        )
        return line, not verdict["failures"]


def _write(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", "utf-8", newline="\n")
