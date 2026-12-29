import json
import re
from datetime import date

import pytest
from pydantic import ValidationError

from trip_quest.baseline import PACKAGE
from trip_quest.models import Draft, Scenario, TripPlan
from trip_quest.world import World, load_scenario

SCENARIOS = ["s1", "s2", "s3", "s4"]


@pytest.fixture(scope="module")
def world():
    return World.load(PACKAGE / "data")


def test_every_item_in_the_package_is_loaded(world):
    assert (len(world.transport), len(world.hotels), len(world.activities)) == (14, 9, 30)
    assert set(world.rules.destinations) == {"ETH", "ATH", "LON"}


@pytest.mark.parametrize("name", SCENARIOS)
def test_scenarios_load(name):
    scenario = load_scenario(PACKAGE / "scenarios" / f"{name}.json")
    assert scenario.scenario_id == name and scenario.nights == 4 and len(scenario.travelers) == 5


def test_opening_hours_follow_the_day_of_the_week(world):
    spa = world.activities["A-ETH-08"]
    assert spa.hours_on(date(2027, 3, 11)) == (600, 1080)
    assert spa.hours_on(date(2027, 3, 12)) == (600, 840)
    assert spa.hours_on(date(2027, 3, 13)) is None


def test_every_time_written_in_a_note_is_understood(world):
    """A note with an hour is a rule in words. One the code does not read would be a rule nobody checks."""
    noted = {a.id for a in world.activities.values() if re.search(r"\d\d:\d\d", a.notes)}
    assert noted == {a.id for a in world.activities.values() if a.fixed_start is not None}
    assert world.activities["A-ETH-02"].fixed_start == 480


def test_every_closed_day_written_in_a_note_is_in_the_opening_days(world):
    names = {"שני": 0, "שבת": 5}
    for activity in world.activities.values():
        if found := re.search(r"סגור\w* ב(?:ימי )?(\w+)", activity.notes):
            assert names[found[1]] not in activity.weekdays, activity.id


def test_menu_holds_one_destination_only(world):
    menu = world.menu("ATH")
    assert {x.city for group in menu for x in group} == {"ATH"}
    assert sum(len(group) for group in menu) == 4 + 3 + 10


def test_official_example_plan_fits_the_model():
    raw = json.loads((PACKAGE / "output-format" / "example_trip_plan.json").read_text("utf-8"))
    plan = TripPlan.model_validate(raw)
    assert TripPlan.model_validate(plan.to_official()) == plan


def test_a_text_total_is_rejected():
    raw = json.loads((PACKAGE / "output-format" / "example_trip_plan.json").read_text("utf-8"))
    raw["budget"]["total"] = str(raw["budget"]["total"])
    with pytest.raises(ValidationError):
        TripPlan.model_validate(raw)


@pytest.mark.parametrize("start", ["8:00", "24:10", "12:60", "noon"])
def test_a_draft_rejects_bad_clock_times(start):
    visit = {"date": "2027-03-11", "activity_id": "A-ETH-01", "start": start, "traveler_ids": ["noa"]}
    with pytest.raises(ValidationError):
        Draft.model_validate({"destination": "ETH", "traveler_ids": ["noa"], "transport": [], "lodging": [], "visits": [visit]})


def test_a_draft_has_no_place_for_prices():
    with pytest.raises(ValidationError):
        Draft.model_validate(
            {"destination": "ETH", "traveler_ids": ["noa"], "transport": [], "lodging": [], "visits": [], "total": 5}
        )


def test_scenario_rejects_a_trip_that_ends_before_it_starts():
    raw = json.loads((PACKAGE / "scenarios" / "s1.json").read_text("utf-8"))
    raw["trip"]["end_date"] = "2027-03-01"
    with pytest.raises(ValidationError):
        Scenario.model_validate(raw)
