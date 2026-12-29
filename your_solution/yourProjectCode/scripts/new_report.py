"""Puts the scores of the six new scenarios, and what they cost, into evaluation/NEW_RESULTS.md.

    uv run python scripts/new_report.py

The scoring itself is in new_results.py, which was locked before the first of these runs.
"""

from __future__ import annotations

import json
from pathlib import Path

from comparison_results import filled
from new_results import ARMS, NEW, RECORDED, counted_run, table

from trip_quest.config import EVALUATION

DOCUMENT = EVALUATION / "NEW_RESULTS.md"
MODEL = "claude-haiku-5-5"


def costs(model: str, root: Path = RECORDED) -> list[str]:
    """Output tokens and requests of every counted run."""
    rows = ["| תרחיש | " + " | ".join(ARMS.values()) + " |", "|---|" + "---|" * len(ARMS)]
    totals = {arm: [0, 0] for arm in ARMS}
    for name in json.loads((NEW / "answers.json").read_text("utf-8")):
        cells = []
        for arm in ARMS:
            folder = counted_run(root / arm / model / name)
            used = json.loads((folder / "result.json").read_text("utf-8"))["usage"] if folder else {}
            tokens, requests = int(used.get("output_tokens", 0)), int(used.get("requests", 0))
            totals[arm] = [totals[arm][0] + tokens, totals[arm][1] + requests]
            cells.append(f"{tokens:,} ({requests})")
        rows.append(f"| {name} | " + " | ".join(cells) + " |")
    return [*rows, "| **סך הכול** | " + " | ".join(f"**{t:,} ({n})**" for t, n in totals.values()) + " |"]


def tables() -> dict[str, str]:
    return {"scores": "\n".join(table(MODEL)), "costs": "\n".join(costs(MODEL))}


if __name__ == "__main__":
    DOCUMENT.write_bytes(filled(DOCUMENT.read_text("utf-8"), tables()).encode("utf-8"))
