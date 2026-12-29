import json

import pytest
from plans import clean_draft, plan_with

from trip_quest.analysis import read_plan
from trip_quest.baseline import PACKAGE, RUNS
from trip_quest.metrics import quality, separated, usage_of_response, wishes
from trip_quest.models import TripPlan
from trip_quest.rules import assemble
from trip_quest.world import World, load_scenario

WORLD = World.load(PACKAGE / "data")
S3 = load_scenario(PACKAGE / "scenarios" / "s3.json")


@pytest.fixture
def plan():
    """Noa has a quiet hotel and nature. Nobody has a night out."""
    return assemble(clean_draft(S3), S3, WORLD)


def status(plan):
    return {(w["traveler_id"], w["wish"]): w["status"] for w in wishes(plan, S3, WORLD)}


def test_a_wish_is_met_explained_or_silent(plan):
    assert status(plan) == {("noa", "שקט"): "met", ("noa", "טבע"): "met", ("itai", "חיי לילה"): "silent"}
    reason = {"traveler_id": "itai", "issue": "איתי ביקש חיי לילה", "decision": "אין", "reason": "תקציב"}
    explained = plan_with(plan, lambda raw: raw.update(tradeoffs=[reason]))
    assert status(explained)["itai", "חיי לילה"] == "explained"
    other = plan_with(plan, lambda raw: raw.update(tradeoffs=[reason | {"traveler_id": "noa"}]))
    assert status(other)["itai", "חיי לילה"] == "silent"


def test_quality_is_reported_as_separate_numbers(plan):
    found = quality(plan, S3, WORLD)
    assert found["idle_traveler_days"] == 0 and found["full_traveler_days"] == 15
    assert found["repeat_visits"] == 10  # the same snorkeling three times, for five people
    assert found["distinct_activities"] == 1
    assert found["activity_hours_per_traveler"] == 9.0
    # Ready at 08:55 on the first day, out of the hotel by 16:00 four days later.
    assert found["hours_at_destination"] == pytest.approx(4 * 24 + 16 - (8 + 55 / 60), abs=0.05)
    assert found["shared_full_days"] == 3


def test_an_idle_day_counts_once_per_traveler(plan):
    def cancel(raw):
        raw["days"][2]["items"] = []

    assert quality(plan_with(plan, cancel), S3, WORLD)["idle_traveler_days"] == 5


def test_usage_comes_from_the_saved_response():
    run = RUNS / "claude-haiku-5-5" / "s2" / "run-01"
    found = usage_of_response(json.loads((run / "response_raw.json").read_text("utf-8")))
    assert found == {
        "requests": 1,
        "input_tokens": 22130,
        "output_tokens": 19206,
        "thinking_tokens": 15720,
        "model_seconds": 80.1,
    }


@pytest.mark.parametrize(
    ("ours", "theirs", "expected"),
    [([1, 2, 3], [4, 5, 6], True), ([1, 2, 4], [4, 5, 6], False), ([4, 5, 6], [1, 2, 3], True), ([0, 0], [0, 0], False)],
)
def test_a_difference_is_named_only_when_the_runs_do_not_overlap(ours, theirs, expected):
    assert separated(ours, theirs) is expected


def test_metrics_can_read_every_baseline_plan():
    count = 0
    for output in sorted((RUNS / "claude-haiku-5-5").glob("*/run-*/output.txt")):
        raw = read_plan(output.read_bytes().decode("utf-8"))
        scenario = load_scenario(PACKAGE / "scenarios" / f"{output.parent.parent.name}.json")
        for each in raw.get("alternatives") or [raw]:
            plan = TripPlan.model_validate(each)
            assert quality(plan, scenario, WORLD) and wishes(plan, scenario, WORLD)
            count += 1
    assert count == 12
