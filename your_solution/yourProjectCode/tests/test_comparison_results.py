"""The tables of C1. Written after the runs, and before the owner's reading of the sentences existed."""

import importlib.util
import sys

import pytest

from trip_quest.config import PROJECT

spec = importlib.util.spec_from_file_location("comparison_results", PROJECT / "scripts" / "comparison_results.py")
results = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = results
spec.loader.exec_module(results)

SOURCES = {"1": "text-01/4", "2": "text-02/1", "3": "text-01/2"}


def row(arm, run, claude=0, owner=0, unknown=0, tokens=100, answered=True):
    read = {"claude": claude, "owner": owner, "unknown": unknown} if answered else dict.fromkeys(("claude", "owner", "unknown"))
    return {"arm": arm, "scenario": "s2", "run": run, "answered": answered, "output_tokens": tokens, **read}


def arm(name, *runs):
    return [row(name, f"run-{n:02d}", **run) for n, run in enumerate(runs, 1)]


def test_the_owners_labels_go_back_to_the_sentences_they_came_from():
    answers = {"1": {"verdict": "false"}, "2": {"verdict": "true"}, "3": {"verdict": "not_checkable", "note": "חסר"}}
    assert results.owner_labels(answers, SOURCES) == {("text-01", 4): True, ("text-02", 1): False, ("text-01", 2): None}


@pytest.mark.parametrize("answers", [{"1": {"verdict": "false"}}, {str(n): {} for n in (1, 2, 3)}])
def test_a_label_that_is_missing_stops_the_report(answers):
    with pytest.raises(ValueError):
        results.owner_labels(answers, SOURCES)


def test_a_difference_in_reasons_needs_both_readings():
    good, bad = arm("solo", *[{"claude": 0, "owner": 0}] * 3), arm("single", *[{"claude": 2, "owner": 2}] * 3)
    assert results.better(good, bad, "reasons") and not results.better(bad, good, "reasons")
    assert not results.better(good, arm("single", *[{"claude": 2, "owner": 0}] * 3), "reasons")
    assert not results.better(good, arm("single", *[{"claude": 0, "owner": 2}] * 3), "reasons")


def test_one_run_that_is_as_good_is_enough_to_say_nothing():
    good, bad = arm("solo", *[{}] * 3), arm("single", {}, {"claude": 4, "owner": 4}, {"claude": 4, "owner": 4})
    assert not results.better(good, bad, "reasons")


def test_what_the_owner_could_not_check_can_only_weaken_a_claim():
    good = arm("solo", {"unknown": 3}, {}, {})
    assert not results.better(good, arm("single", *[{"claude": 2, "owner": 2}] * 3), "reasons")


def test_a_run_with_no_answer_leaves_nothing_to_claim_about_reasons_but_its_tokens_count():
    short = arm("team", {"tokens": 900}, {"tokens": 900}, {"tokens": 900, "answered": False})
    others = arm("solo", *[{"claude": 3, "owner": 3}] * 3)
    assert not results.better(short, others, "reasons") and not results.better(others, short, "reasons")
    assert results.better(others, short, "output_tokens")


def test_the_real_runs_are_all_there():
    rows = results.runs()
    assert len(rows) == 27 and sum(r["answered"] for r in rows) == 25
    assert all(r["violations"] == 0 for r in rows if r["answered"])


def test_the_report_shows_what_the_script_counts():
    text = results.DOCUMENT.read_text("utf-8")
    assert results.filled(text, results.tables()) == text


def test_every_disagreement_between_the_two_readers_is_published():
    mine, theirs = results.both_readings()
    apart = [k for k in mine if mine[k] != theirs[k]]
    assert apart and results.disagreements([]).count("\n") == len(apart) + 1
