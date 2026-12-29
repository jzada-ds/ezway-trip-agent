"""Checks saved single-agent answers. Reads the evidence and never changes it: results go to each run's `derived/` folder.

The verdict on hard constraints is the official validator's, imported unchanged. `gap_findings` covers what it lets through.
"""

from __future__ import annotations

import copy
import datetime as dt
import importlib.util
import json
import re
import sys
from collections import Counter
from functools import cache
from pathlib import Path
from types import ModuleType
from typing import Any

from trip_quest.baseline import PACKAGE

_BLOCK = re.compile(r"^(`{3,})[a-z]*[ \t]*\n(.*?)\n\1", re.S | re.M)
_SINGLE_DEPARTURE = re.compile(r"יציאה אחת ביום, (\d\d:\d\d)")


@cache
def official() -> ModuleType:
    spec = importlib.util.spec_from_file_location("official_validate", PACKAGE / "selfValidationTool" / "validate.py")
    module = importlib.util.module_from_spec(spec)
    keep, sys.dont_write_bytecode = sys.dont_write_bytecode, True  # leave no cache file in the official package
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = keep
    return module


@cache
def world() -> Any:
    return official().World(str(PACKAGE / "data"))


def load_scenario(scenario: str) -> dict[str, Any]:
    return json.loads((PACKAGE / "scenarios" / f"{scenario}.json").read_text("utf-8"))


def read_blocks(text: str) -> list[Any]:
    found = []
    for _, block in _BLOCK.findall(text.replace("\r\n", "\n")):
        try:
            found.append(json.loads(block))
        except ValueError:
            found.append(None)
    return found


def read_plan(text: str) -> dict[str, Any] | None:
    return next((b for b in read_blocks(text) if isinstance(b, dict) and "status" in b), None)


def check(plan: dict[str, Any], scenario: dict[str, Any]) -> tuple[list[str], list[str], dict[str, Any]]:
    """The official validator's failures, warnings and own cost calculation, on a copy of the plan."""
    plan = copy.deepcopy(plan)
    failures, warnings = official().check_trip_plan(world(), scenario, plan)
    return failures, warnings, plan.get("_computed", {})


def _gaps(plan: dict[str, Any], computed: dict[str, Any], warnings: list[str]) -> list[str]:
    found = []
    declared = plan.get("budget", {}).get("by_category", {})
    for category, amount in computed.get("by_category", {}).items():
        if abs(declared.get(category, 0) - amount) > 1:
            found.append(f"by_category: {category} is declared as {declared.get(category, 0)}, computed as {amount}")
    for date, times in Counter(d.get("date") for d in plan.get("days", [])).items():
        if times > 1:
            found.append(f"days: {date} appears twice or more")
    for day in plan.get("days", []):
        for item in day.get("items", []):
            activity = world().acts.get(item.get("activity_id"))
            if not item.get("traveler_ids"):
                found.append(f"{item.get('activity_id')} on {day['date']} has no participants")
            departure = _SINGLE_DEPARTURE.search(activity["notes"] or "") if activity else None
            if departure and item["start"] != departure[1]:
                found.append(f"{item['activity_id']} has a single departure at {departure[1]}, planned at {item['start']}")
    if warnings and not plan.get("tradeoffs"):
        found += [f"wish not met and no tradeoffs: {w}" for w in warnings]
    return found


def _alternative(alternative: dict[str, Any], scenario: dict[str, Any]) -> dict[str, Any]:
    """One alternative of an infeasible answer, checked as the official validator checks it."""
    relaxes = alternative.get("relaxes") or []
    plan = dict(copy.deepcopy(alternative), _relax=relaxes, scenario_id=scenario["scenario_id"])
    failures: list[str] = []
    official().compute(world(), scenario, plan, failures)
    computed = plan.get("_computed", {})
    warnings = official().soft_checks(world(), scenario, plan)
    going = alternative.get("traveler_ids") or [t["id"] for t in scenario["travelers"]]
    return {
        "relaxes": relaxes,
        "destination": alternative.get("destination"),
        "left_out": [t["id"] for t in scenario["travelers"] if t["id"] not in going],
        "official_failures": failures,
        "official_warnings": warnings,
        "gap_findings": _gaps(alternative, computed, warnings),
        "computed": computed,
        "idle_full_days": {t: days for t, days in _idle_full_days(alternative, scenario).items() if t in going},
    }


def _idle_full_days(plan: dict[str, Any], scenario: dict[str, Any]) -> dict[str, list[str]]:
    """Days between arrival and return on which a traveler has nothing planned. Allowed, but worth seeing."""
    start, end = (dt.date.fromisoformat(scenario["trip"][k]) for k in ("start_date", "end_date"))
    full = [str(start + dt.timedelta(days=n)) for n in range(1, (end - start).days)]
    busy = {(d["date"], t) for d in plan.get("days", []) for i in d.get("items", []) for t in i.get("traveler_ids", [])}
    return {t["id"]: [d for d in full if (d, t["id"]) not in busy] for t in scenario["travelers"]}


def analyze_answer(text: str, scenario: dict[str, Any]) -> dict[str, Any]:
    blocks = read_blocks(text)
    plan = read_plan(text)
    if plan is None:
        return {"json_blocks": len(blocks), "official_failures": ["no readable plan"], "gap_findings": []}
    failures, warnings, computed = check(plan, scenario)
    if plan["status"] == "infeasible":
        alternatives = [_alternative(a, scenario) for a in plan.get("alternatives") or []]
        gaps = [f"alternative {n}: {g}" for n, a in enumerate(alternatives, 1) for g in a["gap_findings"]]
        return {
            "json_blocks": len(blocks),
            "status": plan["status"],
            "official_failures": failures,
            "official_warnings": warnings,
            "gap_findings": gaps,
            "alternatives": alternatives,
        }
    return {
        "json_blocks": len(blocks),
        "status": plan["status"],
        "destination": plan.get("destination"),
        "official_failures": failures,
        "official_warnings": warnings,
        "gap_findings": _gaps(plan, computed, warnings),
        "computed": computed,
        "activities": sum(len(d.get("items", [])) for d in plan.get("days", [])),
        "idle_full_days": _idle_full_days(plan, scenario),
    }


def analyze_runs(root: Path) -> dict[str, dict[str, Any]]:
    return {
        output.parent.relative_to(root).as_posix(): analyze_answer(
            output.read_bytes().decode("utf-8"), load_scenario(output.parent.parent.name)
        )
        for output in sorted(root.glob("*/*/run-*/output.txt"))
    }


def save_reports(root: Path, reports: dict[str, dict[str, Any]]) -> None:
    rows = ["# תוצאות הריצות", "", "נוצר על ידי `trip-quest analyze`. הפרות לפי `validate.py` ללא שינוי. ב-`infeasible` מופיעים היעד והעלות של כל חלופה.", ""]
    rows += ["| ריצה | סטטוס | יעד | עלות | הפרות קשיחות | פערים נוספים |", "|---|---|---|---|---|---|"]
    for run, report in reports.items():
        derived = root / run / "derived"
        derived.mkdir(exist_ok=True)
        text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        (derived / "analysis.json").write_text(text, encoding="utf-8", newline="\n")
        plans = report.get("alternatives") or [report]
        rows.append(
            f"| `{run}` | {report.get('status', '-')} | {', '.join(str(p.get('destination', '-')) for p in plans)} "
            f"| {', '.join(str(p.get('computed', {}).get('total', '-')) for p in plans)} "
            f"| {len(report['official_failures'])} | {len(report['gap_findings'])} |"
        )
    (root / "RESULTS.md").write_text("\n".join(rows) + "\n", encoding="utf-8", newline="\n")
