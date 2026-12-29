"""The auditor's exam. Every reason in it gets past the code, so only a reader can tell the true from the false."""

import json

import pytest

from trip_quest.cases import CASES, labels, load_case
from trip_quest.claims import check_narrative
from trip_quest.rules import check

NAMES = sorted(p.stem for p in CASES.glob("*-*.json"))
TESTS = [n for n in NAMES if n.startswith("test")]


@pytest.mark.parametrize("name", NAMES)
def test_code_alone_finds_nothing_wrong(name):
    case = load_case(name)
    assert check(case.plan, case.scenario, case.world, relaxes=case.relaxes).hard == []
    found = check_narrative(case.narrative, case.plan, case.scenario, case.world)
    assert [v.message for v in found if v.severity == "hard"] == []


@pytest.mark.parametrize("name", NAMES)
def test_every_reason_has_an_answer_that_the_agent_never_sees(name):
    answers = labels()[name]
    assert len(answers) == len(load_case(name).narrative.tradeoffs)
    assert all(bool(a["why_false"]) is not a["true"] for a in answers)
    assert "why_false" not in (CASES / f"{name}.json").read_text("utf-8")


def test_half_of_the_exam_is_true():
    answers = [a["true"] for name in TESTS for a in labels()[name]]
    assert (len(answers), sum(answers)) == (24, 12)


def test_a_case_can_change_limits_dates_and_prices():
    case = load_case("test-2")
    assert case.scenario.group_budget_ils == 13500 and str(case.scenario.trip.start_date) == "2027-04-08"
    assert case.scenario.by_id["ran"].personal_budget_ils == 2700
    assert case.world.activities["A-ETH-07"].price_pp == 150


def test_the_exam_repeats_nothing_from_the_failure_log():
    from trip_quest.baseline import SOLUTION

    log = (SOLUTION / "stage1-single-agent" / "failure-log.md").read_text("utf-8")
    for name in NAMES:
        for t in json.loads((CASES / f"{name}.json").read_text("utf-8"))["tradeoffs"]:
            assert t["reason"] not in log
