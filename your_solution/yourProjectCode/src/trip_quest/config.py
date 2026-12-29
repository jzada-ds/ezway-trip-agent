"""Project settings. Everything here is local to this project: no global Claude Code or Windows setting is touched."""

from __future__ import annotations

import os
from pathlib import Path

from trip_quest.ledger import USD

PROJECT = Path(__file__).resolve().parents[2]
RUNS_DIR = Path(os.environ.get("TRIP_QUEST_RUNS_DIR") or PROJECT / "runs")
"""Not in git. Two checkouts that share it also share the budget and the limit on parallel runs."""
LEDGER = RUNS_DIR / "ledger.jsonl"
EVALUATION = PROJECT / "evaluation"

BUDGET_CAP = int(float(os.environ.get("TRIP_QUEST_MAX_COST_USD") or "10") * USD)
BUDGET_ALERT = min(3 * USD, BUDGET_CAP * 3 // 5)
"""Spending stops here once, until someone says it may go on."""

CLAUDE_CONFIG_DIR = Path(os.environ.get("TRIP_QUEST_CLAUDE_CONFIG_DIR") or Path.home() / ".trip-quest" / "claude-config")
"""A Claude Code login of its own, so the developer's normal configuration is neither read nor changed."""
