"""Turns a finished run into the two official files, after the official validator has read them."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any

from trip_quest.analysis import official, world
from trip_quest.orchestrator import Result

SOURCE = Path(__file__).parent


class NotReady(RuntimeError):
    pass


def official_verdict(result: Result, raw: dict[str, Any]) -> dict[str, list[str]]:
    """`raw` is the scenario as the validator reads it."""
    if result.plan is None:
        return {"failures": [f"no plan: {result.status}"], "warnings": []}
    failures, warnings = official().check_trip_plan(world(), raw, copy.deepcopy(result.plan))
    if result.trace is None:  # one agent talks to nobody, so there is no trace to check
        return {"failures": failures, "warnings": warnings}
    more, others = official().check_trace(result.trace, raw, result.status)
    return {"failures": failures + more, "warnings": warnings + others}


def publish_answer(result: Result, raw: dict[str, Any], folder: Path) -> None:
    if result.trace is None:
        raise NotReady("no trace: only the team's answers are published")
    if failures := official_verdict(result, raw)["failures"]:
        raise NotReady("; ".join(failures))
    for name, value in (("trip_plan", result.plan), ("trace", result.trace)):
        text = json.dumps(value, ensure_ascii=False, indent=2) + "\n"
        (folder / f"{name}_{raw['scenario_id']}.json").write_text(text, "utf-8", newline="\n")


def code_sha256() -> str:
    """One fingerprint of the code and the prompts, so a saved run says what produced it."""
    files = sorted(p for p in SOURCE.rglob("*") if p.suffix in (".py", ".md"))
    parts = [f"{p.relative_to(SOURCE).as_posix()} {p.read_bytes().replace(b'\r\n', b'\n').hex()}" for p in files]
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()
