"""The page shows recorded runs, word for word, and opens from the disk with no server and no network."""

import importlib.util
import json
import re
import sys

from trip_quest.config import EVALUATION, PROJECT


def _script():
    spec = importlib.util.spec_from_file_location("build_viewer", PROJECT / "scripts" / "build_viewer.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["build_viewer"] = module
    spec.loader.exec_module(module)
    return module


viewer = _script()
PAGE = PROJECT / "viewer" / "index.html"


def data():
    found = re.search(r'<script type="application/json" id="data">(.*?)</script>', PAGE.read_text("utf-8"), re.S)
    return json.loads(found[1])


def test_the_saved_page_is_what_the_code_builds_now():
    assert PAGE.read_text("utf-8") == viewer.build()


def test_every_message_on_the_page_was_recorded():
    for run in data()["runs"]:
        saved = [json.loads(x) for x in (EVALUATION / run["source"] / "messages.jsonl").read_text("utf-8").splitlines()]
        assert [(m["sender"], m["to"], m["action"], m["round"], m["summary"]) for m in run["messages"]] == [
            (m["sender"], m["to"], m["action"], m["round"], m["summary"]) for m in saved
        ]
        assert run["model"] in run["source"]


def test_all_four_final_answers_are_there_and_one_run_that_needed_corrections():
    runs = data()["runs"]
    assert {r["scenario"] for r in runs if r["final"]} == {"s1", "s2", "s3", "s4"}
    assert any(max((len(p["rounds"]) for p in r["plans"]), default=0) > 1 for r in runs)


def test_a_round_shows_which_reasons_changed():
    run = next(r for r in data()["runs"] if any(len(p["rounds"]) > 1 for p in r["plans"]))
    first, second, *_ = next(p["rounds"] for p in run["plans"] if len(p["rounds"]) > 1)
    assert first["changed"] == [] and second["changed"]
    assert all(second["reasons"][n] not in first["reasons"] for n in second["changed"])


def test_the_question_has_its_alternatives_and_what_each_choice_leads_to():
    question = data()["question"]
    assert [a["n"] for a in question["alternatives"]] == [1, 2, 3]
    assert all(a["after"]["status"] == "feasible" for a in question["alternatives"])
    assert any(a["after"]["conditions"] for a in question["alternatives"])


def test_nothing_is_loaded_from_outside():
    text = PAGE.read_text("utf-8")
    assert not re.search(r"""(?:src|href)=["'](?:https?:)?//|@import|url\(\s*["']?http|fetch\(|XMLHttpRequest""", text)
