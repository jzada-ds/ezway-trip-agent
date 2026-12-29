"""How the runs on the six new scenarios are scored. Written before any of them ran."""

import importlib.util
import json
import shutil
import sys

from trip_quest.baseline import PACKAGE, RUNS
from trip_quest.config import EVALUATION, PROJECT

spec = importlib.util.spec_from_file_location("new_results", PROJECT / "scripts" / "new_results.py")
new_results = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = new_results  # dataclasses look their module up by name
spec.loader.exec_module(new_results)

RAW = {s: json.loads((PACKAGE / "scenarios" / f"{s}.json").read_text("utf-8")) for s in ("s2", "s4")}
CAN = {"possible": {"ETH": 1}}
CANNOT = {"possible": {}, "ways_out": ["budget", "passport"]}


def result(tmp_path, status, **files):
    folder = tmp_path / "run-01"
    folder.mkdir()
    (folder / "result.json").write_text(json.dumps({"status": status, "usage": {"output_tokens": 5}}), "utf-8")
    for name, source in files.items():
        shutil.copy(source, folder / name.replace("_txt", ".txt").replace("_json", ".json"))
    return folder


def test_a_plan_is_right_only_if_there_is_one_and_it_breaks_nothing(tmp_path):
    folder = result(tmp_path, "answered", output_txt=RUNS / "claude-haiku-5-5" / "s2" / "run-01" / "output.txt")
    scored = new_results.score(folder, RAW["s2"], CAN)
    assert (scored.answer, scored.right_status, scored.violations, scored.good) == ("feasible", True, 0, True)
    wrong = new_results.score(folder, RAW["s2"], CANNOT)
    assert not wrong.right_status and not wrong.good
    poorer = RAW["s2"] | {"group_budget_ils": 1000}
    assert new_results.score(folder, poorer, CAN).violations > 0 and not new_results.score(folder, poorer, CAN).good


def test_legal_ways_out_are_counted_one_by_one(tmp_path):
    source = EVALUATION / "team_runs" / "claude-haiku-5-5" / "s4" / "run-01" / "trip_plan.json"
    folder = result(tmp_path, "infeasible", trip_plan_json=source)
    scored = new_results.score(folder, RAW["s4"], CANNOT)
    assert (scored.answer, scored.right_status, scored.legal, scored.good) == ("infeasible", True, 3, True)
    plan = json.loads((folder / "trip_plan.json").read_text("utf-8"))
    plan["alternatives"][0]["transport"] = []
    (folder / "trip_plan.json").write_text(json.dumps(plan), "utf-8")
    broken = new_results.score(folder, RAW["s4"], CANNOT)
    assert broken.legal == 2 and broken.violations > 0 and not broken.good


def test_a_run_without_an_answer_is_a_failure(tmp_path):
    scored = new_results.score(result(tmp_path, "unresolved"), RAW["s2"], CAN)
    assert (scored.answer, scored.right_status, scored.good) == ("unresolved", False, False)


def test_an_interrupted_run_is_not_the_result(tmp_path):
    arm = tmp_path / "team" / "claude-haiku-5-5" / "n1"
    for name, status in (("run-01", "interrupted"), ("run-02", "unresolved")):
        (arm / name).mkdir(parents=True)
        (arm / name / "result.json").write_text(json.dumps({"status": status, "usage": None}), "utf-8")
    assert new_results.counted_run(arm).name == "run-02"
