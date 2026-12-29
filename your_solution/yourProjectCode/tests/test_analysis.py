import json

import pytest

from trip_quest.analysis import analyze_answer, load_scenario, read_blocks, read_plan
from trip_quest.baseline import RUNS

PEOPLE = ["noa", "dana", "itai", "ran", "yael"]


def plan(**changes):
    """A small valid s3 plan in the official format, made only to test the checks."""
    base = {
        "scenario_id": "s3",
        "status": "feasible",
        "destination": "ETH",
        "traveler_ids": PEOPLE,
        "transport": [
            {"transport_id": "T-ETH-F1", "date": "2027-03-21", "traveler_ids": PEOPLE},
            {"transport_id": "T-ETH-R2", "date": "2027-03-25", "traveler_ids": PEOPLE},
        ],
        "lodging": [
            {
                "hotel_id": "H-ETH-1",
                "check_in": "2027-03-21",
                "check_out": "2027-03-25",
                "rooms": [
                    {"room_type": "double", "traveler_ids": ["noa", "dana"]},
                    {"room_type": "double", "traveler_ids": ["itai", "ran"]},
                    {"room_type": "single", "traveler_ids": ["yael"]},
                ],
            }
        ],
        "days": [day("2027-03-22", item("A-ETH-02", "08:00", "13:00", PEOPLE))],
        "documents": [],
        "budget": {"total": 13500, "by_category": {"transport": 2800, "lodging": 9600, "activities": 1100}},
        "tradeoffs": [{"traveler_id": "itai", "issue": "i", "decision": "d", "reason": "r"}],
    }
    return base | changes


def day(date, *items):
    return {"date": date, "items": list(items)}


def item(activity, start, end, people):
    return {"activity_id": activity, "start": start, "end": end, "traveler_ids": people}


def answer(*blocks):
    return "הסבר\n" + "\n".join(f"```json\n{json.dumps(b, ensure_ascii=False, indent=2)}\n```" for b in blocks)


def analyze(changed):
    return analyze_answer(answer(changed), load_scenario("s3"))


def test_a_clean_plan_has_no_findings():
    report = analyze(plan())
    assert report["official_failures"] == [] and report["gap_findings"] == []
    assert report["computed"]["total"] == 13500


def test_official_failures_are_passed_through():
    broken = plan(budget={"total": 1, "by_category": {}})
    assert any("budget.total" in f for f in analyze(broken)["official_failures"])


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"days": [day("2027-03-22", item("A-ETH-02", "09:00", "14:00", PEOPLE))]}, "single departure"),
        ({"budget": {"total": 13500, "by_category": {"transport": 1, "lodging": 9600, "activities": 1100}}}, "by_category"),
        ({"days": [day("2027-03-22", item("A-ETH-08", "10:00", "12:00", []))]}, "no participants"),
        ({"days": [day("2027-03-22"), day("2027-03-22")]}, "twice"),
    ],
)
def test_gaps_of_the_official_validator_are_found(changes, expected):
    assert any(expected in f for f in analyze(plan(**changes))["gap_findings"])


def test_wish_without_a_plan_or_a_tradeoff_is_found():
    assert any("wish" in f for f in analyze(plan(tradeoffs=[]))["gap_findings"])


def test_days_without_anything_to_do_are_counted_per_traveler():
    idle = analyze(plan())["idle_full_days"]
    assert idle["noa"] == ["2027-03-23", "2027-03-24"]


def test_extra_code_blocks_are_counted_and_the_plan_is_still_found():
    report = analyze_answer(answer(plan(), [{"step": 1}]), load_scenario("s3"))
    assert report["json_blocks"] == 2 and report["official_failures"] == []


def test_unreadable_answer_is_reported_not_raised():
    assert analyze_answer("אין כאן תוכנית", load_scenario("s3"))["official_failures"] == ["no readable plan"]


def test_every_alternative_of_an_infeasible_answer_is_reported():
    text = (RUNS / "claude-haiku-5-5" / "s4" / "run-01" / "output.txt").read_bytes().decode("utf-8")
    first, second = analyze_answer(text, load_scenario("s4"))["alternatives"]
    assert (first["relaxes"], first["destination"], first["computed"]["total"]) == (["budget"], "LON", 22660)
    assert (second["relaxes"], second["left_out"], second["computed"]["total"]) == (["everyone_travels"], ["yael"], 16790)
    assert first["gap_findings"] == second["gap_findings"] == []


def test_gaps_are_looked_for_inside_alternatives_too():
    text = (RUNS / "claude-haiku-5-5" / "s4" / "run-01" / "output.txt").read_bytes().decode("utf-8")
    plan = read_plan(text)
    plan["alternatives"][1]["budget"]["by_category"]["lodging"] = 1
    report = analyze_answer("```json\n" + json.dumps(plan) + "\n```", load_scenario("s4"))
    assert any("lodging" in g for g in report["alternatives"][1]["gap_findings"])
    assert any(g.startswith("alternative 2:") for g in report["gap_findings"])


def test_a_block_opened_with_more_backticks_is_read_too():
    """In Markdown a fence may be longer than three. One recorded answer uses four, and was first called unreadable."""
    text = 'הסבר\n````json\n{"status": "feasible", "note": "```"}\n````\n'
    assert read_plan(text) == {"status": "feasible", "note": "```"}
    assert read_blocks('```json\n{"a": 1}\n````\n') == [{"a": 1}]  # closed by a longer fence
    assert read_blocks('````json\n{"a": 1}\n```\n') == []  # never closed
