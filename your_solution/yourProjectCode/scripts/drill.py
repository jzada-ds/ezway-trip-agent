"""Two failures caused on purpose in live runs, to see the system meet them. Never part of any result.

    uv run python scripts/drill.py stop  --billing subscription --model claude-haiku-5-5
    uv run python scripts/drill.py error --billing subscription --model claude-haiku-5-5

`stop` kills a run in the middle of a call, and then gives the same command again.
`error` changes the planner's first proposal on its way to the auditor.
Everything is saved under drills/, next to a drill.json that says it was injected.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from trip_quest import batch
from trip_quest.answers import code_sha256
from trip_quest.baseline import PACKAGE
from trip_quest.cli import _open_ledger
from trip_quest.config import PROJECT
from trip_quest.models import Draft
from trip_quest.orchestrator import Team
from trip_quest.planner import PlanTask, Proposal
from trip_quest.rules import assemble, check

DRILLS = PROJECT / "drills"
SCENARIO = "s2"


def everybody_joins_everything(draft: Draft) -> Draft:
    """One mistake that fits any plan: whoever travels takes part in every activity, whatever suits them."""
    visits = [v.model_copy(update={"traveler_ids": list(draft.traveler_ids)}) for v in draft.visits]
    return draft.model_copy(update={"visits": visits})


class Injected(Team):
    """The real team. Only the first proposal is changed, after the planner sent it and before the auditor reads it."""

    async def _propose(self, task: PlanTask, order: str, last: Any, *rest: Any) -> Proposal:
        proposal = await super()._propose(task, order, last, *rest)
        if last is not None:
            return proposal
        broken = everybody_joins_everything(proposal.draft)
        found = check(assemble(broken, task.scenario, task.world), task.scenario, task.world, relaxes=task.relaxes).hard
        marked = {
            "injected": True,
            "what": "everybody_joins_everything, in round 1, between the planner and the auditor",
            "breaks": [v.message for v in found],
            "before": proposal.draft.model_dump(mode="json"),
            "after": broken.model_dump(mode="json"),
        }
        _write(self.folder / "injected.json", marked)
        return proposal.model_copy(update={"draft": broken})


def _write(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", "utf-8", newline="\n")


def _batch(args: argparse.Namespace, root: Path) -> tuple[batch.Batch, batch.Job]:
    series = batch.Batch(args.model, args.billing, _open_ledger(), root, {}, {"injected": True})
    return series, batch.Job("team", SCENARIO, PACKAGE / "scenarios" / f"{SCENARIO}.json")


def run_owed(args: argparse.Namespace) -> None:
    """What the drill starts, kills and starts again."""
    series, job = _batch(args, DRILLS / "stopped")
    asyncio.run(series.run(series.owed([job], 1), 1))


def stop(args: argparse.Namespace) -> None:
    root = DRILLS / "stopped"
    root.mkdir(parents=True)  # a drill is recorded once
    command = [sys.executable, __file__, "owed", "--billing", args.billing, "--model", args.model]
    first = subprocess.Popen(command)
    while not list(root.rglob("*planner*/request.json")):  # the planner was asked and did not answer yet
        if first.poll() is not None:
            raise SystemExit("the first run ended before it could be stopped")
        time.sleep(0.2)
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(first.pid)] if sys.platform == "win32" else ["kill", "-9", str(first.pid)])
    first.wait()
    after_kill = _state(root)
    subprocess.run(command, check=True)
    _write(root / "drill.json", _facts(args) | {"drill": "stop", "after_the_kill": after_kill, "after_the_same_command": _state(root)})
    print(json.dumps(_state(root), ensure_ascii=False, indent=2))


def _state(root: Path) -> dict[str, str]:
    runs = {}
    for run in sorted(p.parent for p in root.rglob("messages.jsonl")):
        result = run / "result.json"
        runs[run.name] = json.loads(result.read_text("utf-8"))["status"] if result.exists() else "no result.json"
    return runs


def error(args: argparse.Namespace) -> None:
    root = DRILLS / "injected"
    root.mkdir(parents=True)
    batch.Team = Injected
    series, job = _batch(args, root)
    asyncio.run(series.run([job], 1))
    _write(root / "drill.json", _facts(args) | {"drill": "error", "runs": _state(root)})


def _facts(args: argparse.Namespace) -> dict[str, Any]:
    return {"injected": True, "scenario": SCENARIO, "model": args.model, "billing": args.billing, "code_sha256": code_sha256()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("drill", choices=["stop", "error", "owed"])
    parser.add_argument("--billing", choices=["subscription", "api"], required=True)
    parser.add_argument("--model", required=True)
    given = parser.parse_args()
    {"stop": stop, "error": error, "owed": run_owed}[given.drill](given)
