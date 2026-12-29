"""Claims judged in invented worlds, against the official validator or against the raw data. Never against claims.py."""

import copy
import json
import math
import random
from collections import Counter
from datetime import date, timedelta

import pytest
from plans import random_plan
from test_rules import OFFICIAL_PREFIX
from unseen import DAYS, at, invent, load

from trip_quest.analysis import official
from trip_quest.claims import check_claim, check_narrative, cost_with, numbers_in
from trip_quest.models import Claim, Narrative, TripPlan
from trip_quest.rules import check

WORLDS = 60


@pytest.fixture(scope="module")
def cases(tmp_path_factory):
    """Invented worlds, each with a few random plans in the official format."""
    rng, found = random.Random("unseen"), []
    for _ in range(WORLDS):
        raw, data = invent(rng)
        scenario, world, official_world = load(tmp_path_factory.mktemp("world"), raw, data)
        plans = [random_plan(rng, scenario, world, mistakes=m) for m in (0, 0, 0.03)]
        found.append((raw, data, scenario, world, official_world, plans))
    return found


def official_failures(official_world, raw, plan) -> tuple[int, list[str]]:
    failures = []
    total, _ = official().compute(official_world, raw, copy.deepcopy(plan), failures)
    return round(total), failures


def people_of(plan, item, day=None) -> set[str]:
    """Who uses an item, read straight from the plan's JSON."""
    if item.startswith("T-") and day is None:
        return {t for x in plan["transport"] if x["transport_id"] == item for t in x["traveler_ids"]}
    if item.startswith("H-") and day is None:
        return {t for x in plan["lodging"] if x["hotel_id"] == item for r in x["rooms"] for t in r["traveler_ids"]}
    days = [d for d in plan["days"] if day in (None, d["date"])]
    return {t for d in days for x in d["items"] if x["activity_id"] == item for t in x["traveler_ids"]}


def test_the_rule_engine_agrees_with_the_official_validator_in_invented_worlds(cases):
    compared, seen = 0, Counter()
    for raw, _, scenario, world, official_world, plans in cases:
        for plan in plans:
            report = check(TripPlan.model_validate(plan), scenario, world)
            if {"foreign_activity", "closed_day"} & {v.code for v in report.hard}:
                continue
            total, failures = official_failures(official_world, raw, plan)
            assert total == report.cost.total
            theirs = Counter(f.split(":")[0] for f in failures)
            ours = Counter(OFFICIAL_PREFIX[v.code] for v in report.hard)
            del ours[None], theirs["budget"], ours["budget"]  # these plans declare a total of zero
            assert ours == theirs, (failures, report.hard)
            seen.update(theirs.keys())
            compared += 1
    assert compared > 100 and {"passport", "documents", "abroad_only", "transport", "lodging", "activity"} <= set(seen)


def test_participation_claims(cases):
    rng, seen = random.Random(1), Counter()
    for raw, data, scenario, world, _, plans in cases:
        for plan in plans:
            model = TripPlan.model_validate(plan)
            items = [x["id"] for name in ("transport", "hotels", "activities") for x in data[name]]
            planned = [x["activity_id"] for d in plan["days"] for x in d["items"]]
            for item in rng.sample(items, 6) + planned[:6]:
                if not any(item == x["id"] for x in data["activities"] + data["hotels"] + data["transport"]):
                    continue
                who = rng.choice(raw["travelers"])["id"]
                day = rng.choice([None, *(d["date"] for d in plan["days"])])
                users = people_of(plan, item, day)
                truth = {
                    "uses": who in users,
                    "skips": bool(users) and who not in users,
                    "left_out": not people_of(plan, item),
                }
                for kind, expected in truth.items():
                    claim = Claim(kind=kind, traveler_id=who, item_ids=[item], date=day)
                    assert check_claim(claim, model, scenario, world).holds is expected, (kind, item, who, day)
                    seen[kind, expected] += 1
    assert min(seen.values()) > 20 and len(seen) == 6


def test_closed_claims_follow_the_opening_days(cases):
    seen = Counter()
    for raw, data, scenario, world, _, plans in cases:
        plan = TripPlan.model_validate(plans[0])
        for activity in data["activities"]:
            day = date.fromisoformat(raw["trip"]["start_date"]) + timedelta(days=1)
            expected = DAYS[day.weekday()] not in activity["days"]
            verdict = check_claim(Claim(kind="closed", item_ids=[activity["id"]], date=day), plan, scenario, world)
            assert verdict.holds is expected
            seen[expected] += 1
    assert min(seen[True], seen[False]) > 50


def test_not_allowed_claims_match_what_the_official_validator_rejects(cases):
    """Put the person in the item, and see whether the official tool objects for a personal reason."""
    seen = Counter()
    for raw, data, scenario, world, official_world, plans in cases:
        plan = plans[0]
        model = TripPlan.model_validate(plan)
        place, day = plan["destination"], raw["trip"]["start_date"]
        for traveler in raw["travelers"]:
            for item in [x for x in data["activities"] + data["hotels"] if x["city"] == place]:
                trial = {"scenario_id": "unseen", "status": "feasible", "destination": place, "transport": []}
                trial |= {"lodging": [], "days": [], "budget": {"total": 0}}
                if "duration_min" in item:
                    if DAYS[date.fromisoformat(day).weekday()] not in item["days"]:
                        continue
                    visit = {"activity_id": item["id"], "start": item["open"], "end": item["close"]}
                    trial["days"] = [{"date": day, "items": [visit | {"traveler_ids": [traveler["id"]]}]}]
                else:
                    room = {"room_type": "single", "traveler_ids": [traveler["id"]]}
                    stay = {"hotel_id": item["id"], "check_in": day, "check_out": raw["trip"]["end_date"]}
                    trial["lodging"] = [stay | {"rooms": [room]}]
                _, failures = official_failures(official_world, raw, trial)
                expected = any(f.split(":")[0] in ("steps", "dietary") for f in failures)
                claim = Claim(kind="not_allowed", traveler_id=traveler["id"], item_ids=[item["id"]])
                assert check_claim(claim, model, scenario, world).holds is expected, (traveler, item)
                seen["item", expected] += 1
            for city in raw["destinations_allowed"]:
                trial = {"scenario_id": "unseen", "destination": city, "traveler_ids": [traveler["id"]]}
                _, failures = official_failures(official_world, raw, trial | {"budget": {"total": 0}})
                expected = any(f.startswith("passport") for f in failures)
                claim = Claim(kind="not_allowed", traveler_id=traveler["id"], item_ids=[city])
                assert check_claim(claim, model, scenario, world).holds is expected
                seen["city", expected] += 1
    assert min(seen.values()) > 30 and len(seen) == 4


def changed(plan, raw, data, item, people):
    """The official-format plan after these people also use one item, edited as plain JSON."""
    plan, kind = copy.deepcopy(plan), item["id"][0]
    if kind == "T":
        same = {x["id"] for x in data["transport"] if x["direction"] == item["direction"]}
        for ticket in plan["transport"]:
            if ticket["transport_id"] in same:
                ticket["traveler_ids"] = [t for t in ticket["traveler_ids"] if t not in people]
        day = raw["trip"]["start_date" if item["direction"] == "outbound" else "end_date"]
        plan["transport"].append({"transport_id": item["id"], "date": day, "traveler_ids": people})
    elif kind == "H":
        moving = [r for s in plan["lodging"] for r in s["rooms"] if set(r["traveler_ids"]) & set(people)]
        for stay in plan["lodging"]:
            stay["rooms"] = [r for r in stay["rooms"] if not set(r["traveler_ids"]) & set(people)]
        dates = {"check_in": raw["trip"]["start_date"], "check_out": raw["trip"]["end_date"]}
        plan["lodging"].append({"hotel_id": item["id"], "rooms": moving} | dates)
    else:
        start = date.fromisoformat(raw["trip"]["start_date"])
        length = (date.fromisoformat(raw["trip"]["end_date"]) - start).days
        day = next(d for n in range(length + 1) if DAYS[(d := start + timedelta(days=n)).weekday()] in item["days"])
        joining = [t for t in people if t not in people_of(plan, item["id"])] or people
        visit = {"activity_id": item["id"], "start": item["open"], "end": item["close"], "traveler_ids": joining}
        plan["days"].append({"date": str(day), "items": [visit]})
    return plan


def test_budget_claims_match_the_official_total_after_the_change(cases):
    rng, seen = random.Random(2), Counter()
    for raw, data, scenario, world, official_world, plans in cases:
        plan = plans[0]
        place, model = plan["destination"], TripPlan.model_validate(plan)
        options = [x for name in ("transport", "hotels", "activities") for x in data[name] if x["city"] == place]
        start = date.fromisoformat(raw["trip"]["start_date"])
        length = (date.fromisoformat(raw["trip"]["end_date"]) - start).days
        trip_days = {DAYS[(start + timedelta(days=n)).weekday()] for n in range(length + 1)}
        for item in [x for x in options if "open" not in x or trip_days & set(x["days"])]:
            who = rng.choice([None, *plan["traveler_ids"]])
            after = changed(plan, raw, data, item, [who] if who else plan["traveler_ids"])
            total, _ = official_failures(official_world, raw, after)
            assert cost_with(model, scenario, world, [item["id"]], who).total == total

            # Move the budget to the exact edge, where a wrong comparison would show.
            for budget, expected in ((total, False), (total - 1, True)):
                edge = scenario.model_copy(update={"group_budget_ils": budget})
                claim = Claim(kind="over_group_budget", traveler_id=who, item_ids=[item["id"]])
                verdict = check_claim(claim, model, edge, world)
                assert verdict.holds is expected
                assert {f"{total:,}", f"{budget:,}"} <= numbers_in(verdict.evidence)

            person = next((t for t in raw["travelers"] if t["id"] == who), None)
            if person and person["personal_budget_ils"] is not None:
                claim = Claim(kind="over_personal_cap", traveler_id=who, item_ids=[item["id"]])
                verdict = check_claim(claim, model, scenario, world)
                judged = copy.deepcopy(after)
                _, exact = official().compute(official_world, raw, judged, [])
                truth = exact[who] > person["personal_budget_ils"]
                assert verdict.holds is truth
                seen["cap", truth] += 1

                # The share of a room can be a fraction, so the edge is the first whole amount that is not exceeded.
                spent = exact[who]
                for cap, over in ((math.ceil(spent), False), (math.ceil(spent) - 1, True)):
                    people = [t.model_copy(update={"personal_budget_ils": cap}) if t.id == who else t for t in scenario.travelers]
                    edge = scenario.model_copy(update={"travelers": tuple(people)})
                    assert check_claim(claim, model, edge, world).holds is over
    assert min(seen.values()) > 20 and len(seen) == 2


def test_arrival_and_departure_hours(cases):
    checked = 0
    for raw, data, scenario, world, _, plans in cases:
        plan, rules = plans[0], data["rules"]
        fares = {x["id"]: x for x in data["transport"]}
        for ticket in plan["transport"]:
            item = fares[ticket["transport_id"]]
            transfer = rules["destinations"][item["city"]]["transfer_min"]
            clock = item["arrive"] if item["direction"] == "outbound" else item["depart"]
            total = int(clock[:2]) * 60 + int(clock[3:])
            buffer = rules["timing"]["flight_checkin_buffer_min" if item["mode"] == "flight" else "bus_buffer_min"]
            total = total + transfer if item["direction"] == "outbound" else total - transfer - buffer
            kind = "arrives_at" if item["direction"] == "outbound" else "leaves_by"
            if not 0 <= total < 1440:
                continue
            for who in ticket["traveler_ids"]:
                verdict = check_claim(Claim(kind=kind, traveler_id=who), TripPlan.model_validate(plan), scenario, world)
                assert verdict.holds and at(total) in numbers_in(verdict.evidence)
                checked += 1
    assert checked > 200


def test_wishes_are_only_those_in_the_scenario(cases):
    every = {w for raw, *_ in cases for t in raw["travelers"] for w in t["wishes"]} | {"לרקוד", "קניות"}
    for raw, _, scenario, world, _, plans in cases:
        for traveler in raw["travelers"]:
            for wish in every:
                claim = Claim(kind="has_wish", traveler_id=traveler["id"], wish=wish)
                verdict = check_claim(claim, TripPlan.model_validate(plans[0]), scenario, world)
                assert verdict.holds is (wish in traveler["wishes"])


def test_a_number_is_accepted_only_when_it_is_the_true_one(cases):
    """The same sentence with the true total and with one that is off by a little."""
    for raw, data, scenario, world, official_world, plans in cases:
        plan = TripPlan.model_validate(plans[0])
        total, _ = official_failures(official_world, raw, plans[0])
        for amount, expected in ((total, set()), (total + 37, {"unsupported_number"})):
            text = {"issue": "תקציב", "decision": "לא הוספנו פעילויות", "reason": f'התוכנית עולה {amount} ש"ח'}
            story = Narrative.model_validate({"tradeoffs": [text | {"claims": [{"kind": "costs"}]}], "wishes": []})
            found = {v.code for v in check_narrative(story, plan, scenario, world)} - {"wish_missing"}
            assert found == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("עלות של ₪2,765", {"2,765"}),
        ("עלות של 2765 שקלים", {"2,765"}),
        ('כ-20 אלף ש"ח', {"20,000"}),
        ("בערך 20 אלף שקל, ולא 21.3 אלף", {"20,000", "21,300"}),
        ("עלות של 2,050 לאדם", {"2,050"}),
        ('עלות של 2050 ש"ח', {"2,050"}),
        ("חוזרים ב-2027", set()),
        ('עלות של 1,350.00 ש"ח', {"1,350"}),
        ("במלון יש 14 מדרגות", {"14 מדרגות"}),
        ("המגבלה היא 10 מדרגות לדנה", {"10 מדרגות"}),
        ("יוצאים ב-9:05 או ב-09:05", {"09:05"}),
        ("14 ש״ח ו-15 ש'ח", {"14", "15"}),
        ("בילינו 180 דקות", {"180 דקות"}),
    ],
)
def test_ways_to_write_a_number(text, expected):
    assert numbers_in(text) == expected


def test_the_invented_worlds_share_nothing_with_the_package():
    from trip_quest.baseline import PACKAGE

    real = {x["id"] for n in ("transport", "hotels", "activities") for x in json.loads((PACKAGE / "data" / f"{n}.json").read_text("utf-8"))}
    rng = random.Random(3)
    for _ in range(20):
        _, data = invent(rng)
        assert not real & {x["id"] for n in ("transport", "hotels", "activities") for x in data[n]}
