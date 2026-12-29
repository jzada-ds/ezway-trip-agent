import copy
import json
import random
from collections import Counter
from datetime import date, timedelta
from fractions import Fraction

import pytest
from plans import clean_draft, plan_with, random_plan

from trip_quest.analysis import official
from trip_quest.analysis import world as official_world
from trip_quest.baseline import PACKAGE
from trip_quest.models import TripPlan
from trip_quest.rules import DraftError, add_months, assemble, check, money
from trip_quest.world import World, load_scenario

SCENARIOS = {n: load_scenario(PACKAGE / "scenarios" / f"{n}.json") for n in ("s1", "s2", "s3", "s4")}
WORLD = World.load(PACKAGE / "data")
S3 = SCENARIOS["s3"]

OFFICIAL_PREFIX: dict[str, str | None] = {
    # The matching failure of the official validator, or None for something it lets through.
    "destination": "destination",
    "abroad_only": "abroad_only",
    "everyone_travels": "everyone_travels",
    "passport": "passport",
    "document_missing": "documents",
    "unknown_document": "documents",
    "unknown_transport": "transport",
    "foreign_transport": "transport",
    "no_service": "transport",
    "ticket_date": "transport",
    "ticket_count": "transport",
    "unknown_hotel": "lodging",
    "foreign_hotel": "lodging",
    "stay_dates": "lodging",
    "room_capacity": "lodging",
    "bed_count": "lodging",
    "steps": "steps",
    "outside_trip": "days",
    "unknown_activity": "grounding",
    "foreign_activity": "activity",
    "closed_day": "activity",
    "closed_hours": "activity",
    "too_short": "activity",
    "dietary": "dietary",
    "before_arrival": "timing",
    "after_departure": "timing",
    "overlap": "overlap",
    "budget_total": "budget",
    "group_budget": "budget",
    "personal_budget": "budget",
    "unknown_traveler": None,
    "duplicate_traveler": None,
    "empty_room": None,
    "stay_outside_trip": None,
    "duplicate_date": None,
    "no_participants": None,
    "fixed_start": None,
    "category_mismatch": None,
    "idle_day": None,
}


@pytest.fixture
def plan():
    return assemble(clean_draft(S3), S3, WORLD)


def codes(plan, scenario=S3, **kw):
    return {v.code for v in check(plan, scenario, WORLD, **kw).violations if v.severity == "hard"}


def raw_scenario(name):
    return json.loads((PACKAGE / "scenarios" / f"{name}.json").read_text("utf-8"))


# --- against the official validator -------------------------------------------------------------------------------


@pytest.mark.parametrize("name", SCENARIOS)
def test_agrees_with_the_official_validator_on_random_plans(name):
    """Same total, and the same number of violations of each kind, on plans from clean to badly broken."""
    rng, scenario, raw = random.Random(name), SCENARIOS[name], raw_scenario(name)
    seen, clean = Counter(), 0
    for n in range(2000):
        candidate = random_plan(rng, scenario, WORLD, mistakes=(0, 0.004, 0.02, 0.06)[n % 4])
        cost = check(TripPlan.model_validate(candidate), scenario, WORLD).cost
        candidate["budget"]["total"] = cost.total + (50 if n % 9 == 0 else 0)
        report = check(TripPlan.model_validate(candidate), scenario, WORLD)

        judged, failures = copy.deepcopy(candidate), []
        total, _ = official().compute(official_world(), raw, judged, failures)
        theirs = Counter(f.split(":")[0] for f in failures)
        ours = Counter(OFFICIAL_PREFIX[v.code] for v in report.hard)
        del ours[None]

        # They leave the price of an unusable item out of their total, so only then may the money differ.
        if {"foreign_activity", "closed_day"} & {v.code for v in report.hard}:
            del theirs["budget"], ours["budget"]
        else:
            assert total == report.cost.total
            assert judged["_computed"]["per_traveler"] == {k: round(v) for k, v in report.cost.per_traveler.items()}
        assert ours == theirs, (failures, report.violations)
        seen.update(theirs.keys())
        clean += not failures
    kinds = {"transport", "lodging", "activity", "timing", "overlap", "steps", "dietary", "days", "budget"}
    assert kinds | {"everyone_travels", "passport"} <= set(seen)
    # Both verdicts are really compared: many plans are valid wherever valid plans exist.
    assert clean == 0 if name == "s4" else clean > 30


@pytest.mark.parametrize("relaxed", ["budget", "passport", "abroad_only", "everyone_travels"])
def test_relaxing_a_constraint_means_the_same_as_in_the_official_validator(relaxed):
    rng, scenario, raw = random.Random(relaxed), SCENARIOS["s4"], raw_scenario("s4")
    changed = 0
    for _ in range(400):
        candidate = random_plan(rng, scenario, WORLD, mistakes=0.01)
        plan = TripPlan.model_validate(candidate)
        candidate["budget"]["total"] = check(plan, scenario, WORLD).cost.total
        plan = TripPlan.model_validate(candidate)
        failures = []
        official().compute(official_world(), raw, dict(copy.deepcopy(candidate), _relax=[relaxed]), failures)
        ours = [v for v in check(plan, scenario, WORLD, relaxes=[relaxed]).hard if OFFICIAL_PREFIX[v.code]]
        if not {"foreign_activity", "closed_day"} & {v.code for v in ours}:
            assert Counter(f.split(":")[0] for f in failures) == Counter(OFFICIAL_PREFIX[v.code] for v in ours)
        changed += len(check(plan, scenario, WORLD).hard) > len(check(plan, scenario, WORLD, relaxes=[relaxed]).hard)
    assert changed > 5


def test_months_match_the_official_calculation():
    for offset in range(800):
        day = date(2027, 1, 1) + timedelta(days=offset)
        assert add_months(day, 3) == official().add_months(day, 3)


# --- assembling a draft -------------------------------------------------------------------------------------------


def test_code_fills_in_everything_an_agent_must_not_calculate(plan):
    assert codes(plan) == set()
    assert plan.days[1].items[0].end == "12:00"
    assert [t.date for t in plan.transport] == [S3.trip.start_date, S3.trip.end_date]
    assert len(plan.days) == 5
    assert plan.budget.total == 2800 + 9600 + 675
    assert plan.budget.by_category == {
        "transport": 2800,
        "lodging": 9600,
        "activities": 675,
        "documents": 0,
        "local_transport": 0,
    }


def test_documents_and_local_transport_come_from_the_rules():
    everyone = [t.id for t in S3.travelers]
    draft = clean_draft(
        S3,
        destination="LON",
        transport=[{"transport_id": t, "traveler_ids": everyone} for t in ("T-LON-F1", "T-LON-R2")],
        lodging=[
            {
                "hotel_id": "H-LON-3",
                "rooms": [
                    {"room_type": "double", "traveler_ids": ["noa", "dana"]},
                    {"room_type": "double", "traveler_ids": ["itai", "ran"]},
                    {"room_type": "single", "traveler_ids": ["yael"]},
                ],
            }
        ],
        visits=[],
    )
    london = assemble(draft, S3, WORLD)
    assert london.documents[0].doc_id == "DOC-UK-ETA" and london.documents[0].traveler_ids == everyone
    assert london.budget.by_category["documents"] == 375
    assert london.budget.by_category["local_transport"] == 1750
    assert codes(london) == set()


def test_a_draft_with_an_invented_item_cannot_be_assembled():
    draft = clean_draft(S3, transport=[{"transport_id": "T-ETH-X9", "traveler_ids": ["noa"]}])
    with pytest.raises(DraftError, match="T-ETH-X9"):
        assemble(draft, S3, WORLD)


def test_a_visit_that_passes_midnight_cannot_be_assembled():
    visit = {"date": "2027-03-22", "activity_id": "A-ETH-07", "start": "22:30", "traveler_ids": ["itai"]}
    with pytest.raises(DraftError, match="A-ETH-07"):
        assemble(clean_draft(S3, visits=[visit]), S3, WORLD)


# --- limits, at the edge ------------------------------------------------------------------------------------------


def with_budget(scenario, **changes):
    return scenario.model_copy(update=changes)


def test_spending_exactly_the_group_budget_is_allowed(plan):
    assert codes(plan, with_budget(S3, group_budget_ils=plan.budget.total)) == set()
    assert codes(plan, with_budget(S3, group_budget_ils=plan.budget.total - 1)) == {"group_budget"}


def ran_with_cap(cap):
    people = tuple(t.model_copy(update={"personal_budget_ils": cap}) if t.id == "ran" else t for t in S3.travelers)
    return with_budget(S3, travelers=people)


def test_spending_exactly_a_personal_cap_is_allowed(plan):
    cost = check(plan, S3, WORLD).cost.per_traveler["ran"]
    assert codes(plan, ran_with_cap(int(cost))) == set()
    assert codes(plan, ran_with_cap(int(cost) - 1)) == {"personal_budget"}


def dana_climbs(limit):
    people = tuple(t.model_copy(update={"max_steps": limit}) if t.id == "dana" else t for t in S3.travelers)
    return with_budget(S3, travelers=people)


@pytest.mark.parametrize(("limit", "expected"), [(8, set()), (7, {"steps"})])
def test_exactly_the_allowed_number_of_steps_is_allowed(limit, expected):
    """No item in the package sits exactly on Dana's real limit, so the limit moves here instead."""
    assert WORLD.activities["A-ETH-01"].steps == 8
    visit = {"date": "2027-03-22", "activity_id": "A-ETH-01", "start": "09:00", "traveler_ids": ["dana"]}
    assert codes(assemble(clean_draft(S3, visits=[visit]), S3, WORLD), dana_climbs(limit)) == expected


@pytest.mark.parametrize(("start", "expected"), [("14:00", set()), ("14:15", {"closed_hours"})])
def test_an_activity_may_end_exactly_at_closing_time(plan, start, expected):
    def move(raw):
        raw["days"][1]["items"][0].update(start=start, end="17:00" if start == "14:00" else "17:15")

    assert codes(plan_with(plan, move)) == expected


@pytest.mark.parametrize(("start", "expected"), [("13:00", set()), ("13:05", {"after_departure"})])
def test_the_last_activity_may_end_exactly_when_the_group_leaves(plan, start, expected):
    people = [t.id for t in S3.travelers]
    end = "16:00" if start == "13:00" else "16:05"

    def add(raw):
        raw["days"][4]["items"] = [{"activity_id": "A-ETH-01", "start": start, "end": end, "traveler_ids": people}]
        raw["budget"]["total"] += 225
        raw["budget"]["by_category"]["activities"] += 225

    assert codes(plan_with(plan, add)) == expected


def test_relaxing_a_rule_silences_only_that_rule(plan):
    tight = with_budget(S3, group_budget_ils=1000, abroad_only=True)
    assert codes(plan, tight) == {"group_budget", "abroad_only"}
    assert codes(plan, tight, relaxes=["budget"]) == {"abroad_only"}


# --- what the official validator lets through ---------------------------------------------------------------------


def edit(raw, path, value):
    *parents, last = path
    for key in parents:
        raw = raw[key]
    raw[last] = value


@pytest.mark.parametrize(
    ("path", "value", "expected"),
    [
        (("budget", "by_category", "lodging"), 1, "category_mismatch"),
        (("days", 1, "items", 0, "traveler_ids"), [], "no_participants"),
        (("days", 2, "date"), "2027-03-22", "duplicate_date"),
        (("transport", 0, "traveler_ids"), ["noa", "dana", "itai", "ran", "yael", "guest"], "unknown_traveler"),
        (("lodging", 0, "rooms", 2, "traveler_ids"), [], "empty_room"),
    ],
)
def test_gaps_of_the_official_validator_are_hard_violations_here(plan, path, value, expected):
    assert expected in codes(plan_with(plan, lambda raw: edit(raw, path, value)))


def test_the_single_departure_of_the_day_is_enforced(plan):
    people = [t.id for t in S3.travelers]
    for start, end, expected in (("08:00", "13:00", False), ("09:00", "14:00", True)):
        jeep = {"activity_id": "A-ETH-02", "start": start, "end": end, "traveler_ids": people}
        assert ("fixed_start" in codes(plan_with(plan, lambda raw: edit(raw, ("days", 1, "items"), [jeep])))) is expected


def test_a_full_day_with_nothing_planned_is_a_question_and_not_a_failure(plan):
    report = check(plan_with(plan, lambda raw: edit(raw, ("days", 2, "items"), [])), S3, WORLD)
    idle = [v for v in report.violations if v.code == "idle_day"]
    assert len(idle) == 1 and idle[0].severity == "quality" and len(idle[0].traveler_ids) == 5


def test_a_violation_names_who_must_fix_it_and_gives_the_numbers(plan):
    found = check(plan, ran_with_cap(100), WORLD).violations
    broken = next(v for v in found if v.code == "personal_budget")
    assert (broken.owner, broken.traveler_ids, broken.limit) == ("planner", ("ran",), 100)
    assert "רן" in broken.message and "100" in broken.message
    athens = plan_with(plan, lambda raw: edit(raw, ("destination",), "ATH"))
    passport = next(v for v in check(athens, S3, WORLD).violations if v.code == "passport")
    assert passport.owner == "travel_agent" and passport.traveler_ids == ("yael",)


def test_half_a_shekel_is_not_rounded_away_in_messages():
    """A share of a room can end in a half, and "6,532 is over the cap of 6,532" would explain nothing."""
    assert money(Fraction(13065, 2)) == '6,532.5 ש"ח'
    assert money(6532) == '6,532 ש"ח'
