"""The live drills break things on purpose. They are marked, kept apart, and every row of the failure table has a proof."""

import asyncio
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
from plans import bare_draft
from team import Script, approve, proposal

from trip_quest.baseline import PACKAGE, SOLUTION
from trip_quest.config import PROJECT
from trip_quest.models import Draft
from trip_quest.world import World, load_scenario

WORLD = World.load(PACKAGE / "data")
S2 = load_scenario(PACKAGE / "scenarios" / "s2.json")
TESTS = Path(__file__).parent


def _script():
    spec = importlib.util.spec_from_file_location("drill", PROJECT / "scripts" / "drill.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["drill"] = module
    spec.loader.exec_module(module)
    return module


drill = _script()
EILAT = {"destination": "ETH", "fixed_cost_cap": 12000, "brief": "מקום שקט לנועה", "reason": "אילת מתאימה"}
REPLAN = {"change": "plan", "request": "לתקן את ההפרה", "reason": "ההפרה היא בתוכנית עצמה"}


def busy():
    """A plan with a visit that some of the travelers must not join."""
    draft = bare_draft(S2, WORLD, "ETH").model_dump(mode="json")
    draft["visits"] = [{"date": "2027-03-14", "activity_id": "A-ETH-03", "start": "10:00", "traveler_ids": ["noa"]}]
    return draft


def test_the_injected_mistake_is_the_same_for_any_plan_and_leaves_the_original_alone():
    draft = Draft.model_validate(busy())
    broken = drill.everybody_joins_everything(draft)
    assert broken.visits[0].traveler_ids == draft.traveler_ids and draft.visits[0].traveler_ids == ["noa"]


def test_an_injected_mistake_is_caught_marked_and_repaired_by_the_planner(tmp_path):
    good = proposal(S2, WORLD, "ETH") | {"draft": busy()}
    script = Script(travel_agent=[EILAT, REPLAN], planner=[good, good], auditor=[approve])
    team = drill.Injected(S2, WORLD, tmp_path / "run", script.connect, facts={"model": "scripted"})
    result = asyncio.run(team.run())
    assert result.status == "feasible" and result.report["rounds"] == {"ETH": 2} and result.report["vetoes"] == 1
    marked = json.loads((tmp_path / "run" / "injected.json").read_text("utf-8"))
    assert marked["injected"] is True and marked["before"] != marked["after"]
    assert "דנה" in script.prompts("planner")[1]


def test_a_run_that_was_killed_is_still_owed(tmp_path):
    from trip_quest.batch import Batch, Job

    batch = Batch("m", "subscription", None, tmp_path, {}, {})
    job = Job("team", "s2", PACKAGE / "scenarios" / "s2.json")
    (tmp_path / "team" / "m" / "s2" / "run-01" / "calls").mkdir(parents=True)  # killed: no result.json
    assert batch.owed([job], 1) == [job]


def test_the_runs_folder_can_be_shared_by_two_checkouts(tmp_path):
    code = "from trip_quest import batch, config; print(config.LEDGER.parent, batch.SLOTS.parent, batch.EVERYDAY, sep='|')"
    env = {**__import__("os").environ, "TRIP_QUEST_RUNS_DIR": str(tmp_path)}
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True).stdout
    assert out.strip().split("|") == [str(tmp_path)] * 3


# --- the table --------------------------------------------------------------------------------------------------------


def test_every_row_of_the_failure_table_names_a_test_or_a_drill_that_exists():
    table = (PROJECT / "FAILURES.md").read_text("utf-8")
    table = re.sub(r"## תרגיל חי.*?(?=^## )", "", table, flags=re.S | re.M)  # its evidence is drills/, checked below
    rows = [line for line in table.splitlines() if line.startswith("| ") and "`" in line]
    tests = {name for p in TESTS.glob("test_*.py") for name in re.findall(r"^def (test_\w+)", p.read_text("utf-8"), re.M)}
    assert len(rows) >= 10
    for row in rows:
        named = re.findall(r"`(test_\w+)`", row)
        assert named, row
        assert set(named) <= tests, set(named) - tests


DRILLS = PROJECT / "drills"


@pytest.mark.skipif(not DRILLS.exists(), reason="no live drill was recorded yet")
def test_a_recorded_drill_is_marked_and_nothing_of_it_was_published():
    runs = [p.parent for p in DRILLS.rglob("messages.jsonl")]
    assert runs
    published = {p.read_text("utf-8") for p in (SOLUTION / "outputs").glob("trip_plan_*.json")}
    for run in runs:
        root = DRILLS / run.relative_to(DRILLS).parts[0]
        assert json.loads((root / "drill.json").read_text("utf-8"))["injected"] is True
        plan = run / "trip_plan.json"
        assert not plan.exists() or plan.read_text("utf-8") not in published
