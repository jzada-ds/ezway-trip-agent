"""Scores the runs on the six new scenarios, by PROTOCOL_2.md section 3. Written before the first of them ran.

The right status comes from the locked answers. Violations come from the official validator, for every architecture.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from trip_quest.analysis import _alternative, check, read_plan
from trip_quest.config import EVALUATION

NEW = EVALUATION / "new_scenarios"
RECORDED = EVALUATION / "comparison" / "new_scenarios"
ARMS = {"single": "סוכן יחיד", "solo": "סוכן יחיד עם כלים ובדיקות", "team": "צוות"}


@dataclass(frozen=True)
class Score:
    answer: str
    right_status: bool
    violations: int
    legal: int | None
    """Alternatives that break nothing but what they declare. Only for an answer that says there is no plan."""
    output_tokens: int | None

    @property
    def good(self) -> bool:
        return self.right_status and self.violations == 0


def score(folder: Path, raw: dict[str, Any], truth: dict[str, Any]) -> Score:
    result = json.loads((folder / "result.json").read_text("utf-8"))
    tokens = (result["usage"] or {}).get("output_tokens")
    if (folder / "output.txt").exists():
        plan = read_plan((folder / "output.txt").read_bytes().decode("utf-8"))
    elif (folder / "trip_plan.json").exists():
        plan = json.loads((folder / "trip_plan.json").read_text("utf-8"))
    else:
        plan = None
    if plan is None:
        name = "unreadable" if result["status"] == "answered" else result["status"]
        return Score(name, False, 0, None, tokens)
    violations = len(check(plan, raw)[0])
    legal = None
    if plan["status"] == "infeasible":
        legal = sum(not _alternative(a, raw)["official_failures"] for a in plan.get("alternatives") or [])
    right = plan["status"] == ("feasible" if truth["possible"] else "infeasible")
    return Score(plan["status"], right, violations, legal, tokens)


def counted_run(folder: Path) -> Path | None:
    """The first run that wasn't stopped from outside. There is one per architecture and scenario."""
    for path in sorted(folder.glob("run-*/result.json")):
        if json.loads(path.read_text("utf-8"))["status"] != "interrupted":
            return path.parent
    return None


def table(model: str, root: Path = RECORDED) -> list[str]:
    truth = json.loads((NEW / "answers.json").read_text("utf-8"))
    rows = ["| תרחיש | התשובה הנכונה | " + " | ".join(ARMS.values()) + " |", "|---|---|" + "---|" * len(ARMS)]
    totals = dict.fromkeys(ARMS, 0)
    for name, expected in truth.items():
        raw, cells = json.loads((NEW / f"{name}.json").read_text("utf-8")), []
        for arm in ARMS:
            folder = counted_run(root / arm / model / name)
            if folder is None:
                cells.append("לא רץ")
                continue
            got = score(folder, raw, expected)
            totals[arm] += got.good
            extra = "" if got.legal is None else f", {got.legal} חלופות חוקיות"
            cells.append(f"{'נכון' if got.good else '**שגוי**'}: `{got.answer}`, {got.violations} הפרות{extra}")
        rows.append(f"| {name} | {'יש תוכנית' if expected['possible'] else 'אין תוכנית'} | " + " | ".join(cells) + " |")
    counts = " | ".join(f"**{totals[arm]} מתוך {len(truth)}**" for arm in ARMS)
    return [*rows, f"| **סטטוס נכון ובלי הפרות** | | {counts} |"]


if __name__ == "__main__":
    print("\n".join(table("claude-haiku-5-5")))
