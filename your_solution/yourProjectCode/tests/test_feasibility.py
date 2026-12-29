import json
import random
import re
from datetime import date

import pytest
from plans import random_plan

from trip_quest.baseline import PACKAGE
from trip_quest.feasibility import relaxation_options, screen
from trip_quest.models import Scenario, TripPlan
from trip_quest.rules import check
from trip_quest.world import World, load_scenario

SCENARIOS = {n: load_scenario(PACKAGE / "scenarios" / f"{n}.json") for n in ("s1", "s2", "s3", "s4")}
WORLD = World.load(PACKAGE / "data")


def blockers(scenario, **kw):
    return {s.destination: {v.code for v in s.violations} for s in screen(scenario, WORLD, **kw)}


def test_known_scenarios():
    """The verdicts of the analysis in the plan, which was made separately and never enters the code."""
    assert blockers(SCENARIOS["s1"]) == {"ETH": set(), "ATH": {"passport"}, "LON": set()}
    assert blockers(SCENARIOS["s2"]) == {"ETH": set(), "ATH": {"passport"}, "LON": {"group_budget", "personal_budget"}}
    assert blockers(SCENARIOS["s3"]) == {"ETH": set(), "ATH": {"passport"}, "LON": set()}
    assert blockers(SCENARIOS["s4"]) == {"ETH": {"abroad_only"}, "ATH": {"passport"}, "LON": {"group_budget"}}


def test_floors_match_the_analysis():
    floors = {s.destination: s for s in screen(SCENARIOS["s1"], WORLD)}
    assert {k: s.floor_total for k, s in floors.items()} == {"ETH": 6240, "ATH": 11205, "LON": 21305}
    assert {k: s.floor_per_traveler["ran"] for k, s in floors.items()} == {"ETH": 1000, "ATH": 2025, "LON": 4165}


@pytest.mark.parametrize("name", SCENARIOS)
def test_no_valid_plan_is_ever_cheaper_than_the_floor(name):
    """If this broke, a solvable scenario could be declared impossible."""
    scenario, rng = SCENARIOS[name], random.Random(name)
    floors = {s.destination: s for s in screen(scenario, WORLD)}
    compared = 0
    for _ in range(1500):
        plan = TripPlan.model_validate(random_plan(rng, scenario, WORLD, mistakes=0))
        report = check(plan, scenario, WORLD)
        if {v.code for v in report.hard} - {"budget_total", "group_budget", "personal_budget", "passport", "abroad_only"}:
            continue
        floor = floors[plan.destination]
        assert report.cost.total >= floor.floor_total
        assert all(report.cost.per_traveler[t] >= amount for t, amount in floor.floor_per_traveler.items())
        compared += 1
    assert compared > 200


def test_every_reason_carries_its_numbers():
    for result in screen(SCENARIOS["s4"], WORLD):
        for violation in result.violations:
            assert re.search(r"\d", violation.message) or violation.code == "abroad_only"
    london = next(s for s in screen(SCENARIOS["s4"], WORLD) if s.destination == "LON")
    assert (london.violations[0].actual, london.violations[0].limit) == (21305, 17000)


def test_each_constraint_of_s4_can_open_it_alone():
    options = relaxation_options(SCENARIOS["s4"], WORLD)
    opened = {(o.relaxes, o.leaves_out): {s.destination for s in o.destinations} for o in options}
    assert opened["budget", ()] == {"LON"}
    assert opened["passport", ()] == {"ATH"}
    assert opened["abroad_only", ()] == {"ETH"}
    assert opened["everyone_travels", ("yael",)] == {"ATH", "LON"}
    assert all(len(o.leaves_out) == 1 for o in options if o.relaxes == "everyone_travels")


def test_a_solvable_scenario_needs_no_relaxation():
    assert relaxation_options(SCENARIOS["s1"], WORLD) == []


# --- the verdict follows the input and not the name of the scenario -----------------------------------------------


def edited(name, change) -> Scenario:
    raw = json.loads((PACKAGE / "scenarios" / f"{name}.json").read_text("utf-8"))
    change(raw)
    return Scenario.model_validate(raw)


def test_a_longer_passport_opens_athens():
    def renew(raw):
        next(t for t in raw["travelers"] if t["id"] == "yael")["passport_expires"] = "2027-06-11"

    assert blockers(edited("s4", renew))["ATH"] == set()
    just_short = edited("s4", lambda raw: raw["travelers"][4].update(passport_expires="2027-06-10"))
    assert blockers(just_short)["ATH"] == {"passport"}


@pytest.mark.parametrize(("budget", "expected"), [(21305, set()), (21304, {"group_budget"})])
def test_the_budget_opens_london_at_the_exact_floor(budget, expected):
    assert blockers(edited("s4", lambda raw: raw.update(group_budget_ils=budget)))["LON"] == expected


def test_a_smaller_budget_closes_a_solvable_scenario():
    poor = edited("s1", lambda raw: raw.update(group_budget_ils=6000))
    assert all(codes for codes in blockers(poor).values())
    assert {o.relaxes for o in relaxation_options(poor, WORLD)} == {"budget", "everyone_travels"}


def test_other_names_and_ids_give_the_same_verdict():
    def rename(raw):
        raw["scenario_id"] = "zz"
        for n, traveler in enumerate(raw["travelers"]):
            traveler.update(id=f"p{n}", name=f"נוסע {n}")

    assert blockers(edited("s4", rename)) == blockers(SCENARIOS["s4"])


def test_a_step_limit_no_hotel_meets_closes_the_destination():
    def limit(raw):
        raw["travelers"][1]["max_steps"] = -1

    assert all("steps" in codes for codes in blockers(edited("s1", limit)).values())


@pytest.mark.parametrize(("limit", "floor"), [(4, 6240), (3, 6640)])
def test_a_hotel_with_exactly_the_allowed_steps_counts(limit, floor):
    """At four steps Dana can use the 4-step hotel. At three only the dearer one without steps is left."""
    dana = edited("s1", lambda raw: raw["travelers"][1].update(max_steps=limit))
    assert next(s for s in screen(dana, WORLD) if s.destination == "ETH").floor_total == floor


def test_a_day_without_service_closes_the_destination():
    """Eilat has no flights or buses on Saturday."""

    def shift(raw):
        raw["trip"].update(start_date="2027-03-13", end_date="2027-03-17")

    assert "no_service" in blockers(edited("s1", shift))["ETH"]
    assert date(2027, 3, 13).weekday() == 5


# --- no solution is written into the system -----------------------------------------------------------------------


def test_code_and_prompts_name_no_scenario_traveler_or_item():
    names = {t.id for s in SCENARIOS.values() for t in s.travelers} | {t.name for t in SCENARIOS["s1"].travelers}
    names |= set(WORLD.transport) | set(WORLD.hotels) | set(WORLD.activities) | set(WORLD.rules.documents)
    names |= set(SCENARIOS) | set(WORLD.rules.destinations) | {d.name for d in WORLD.rules.destinations.values()}
    pattern = re.compile(r"(?<![\w-])(" + "|".join(sorted(map(re.escape, names))) + r")(?![\w-])")
    source = PACKAGE.parent / "your_solution" / "yourProjectCode" / "src"
    files = [p for p in source.rglob("*") if p.suffix in (".py", ".md")]
    assert len(files) > 8
    assert {str(p.name): pattern.findall(p.read_text("utf-8")) for p in files if pattern.search(p.read_text("utf-8"))} == {}
