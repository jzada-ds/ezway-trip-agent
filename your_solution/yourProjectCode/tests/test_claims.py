import pytest
from plans import clean_draft, plan_with
from pydantic import ValidationError

from trip_quest.analysis import read_plan
from trip_quest.baseline import PACKAGE, RUNS
from trip_quest.claims import check_claim, check_narrative, cost_with, numbers_in
from trip_quest.models import Claim, Narrative, TripPlan
from trip_quest.rules import assemble, price
from trip_quest.world import World, load_scenario

SCENARIOS = {n: load_scenario(PACKAGE / "scenarios" / f"{n}.json") for n in ("s1", "s2", "s3", "s4")}
WORLD = World.load(PACKAGE / "data")
S3 = SCENARIOS["s3"]


def stage1(run, alternative=None) -> TripPlan:
    """A plan exactly as the single agent wrote it."""
    raw = read_plan((RUNS / "claude-haiku-5-5" / run / "output.txt").read_bytes().decode("utf-8"))
    return TripPlan.model_validate(raw if alternative is None else raw["alternatives"][alternative])


def verdict(plan, scenario, kind, *items, who=None, **more):
    claim = Claim(kind=kind, traveler_id=who, item_ids=list(items), **more)
    return check_claim(claim, plan, scenario, WORLD)


@pytest.fixture
def plan():
    return assemble(clean_draft(S3), S3, WORLD)


# --- the false statements the single agent really made ------------------------------------------------------------


def test_failure_1_a_flight_that_was_said_to_break_a_personal_cap():
    found = verdict(stage1("s2/run-01"), SCENARIOS["s2"], "over_personal_cap", "T-ETH-R2", who="ran")
    assert not found.holds
    assert {"2,765", "3,200"} <= numbers_in(found.evidence)


def test_failure_3_giving_up_a_cruise_that_is_not_in_the_plan_that_day():
    plan, s2 = stage1("s2/run-03"), SCENARIOS["s2"]
    assert not verdict(plan, s2, "skips", "A-ETH-04", who="ran", date="2027-03-12").holds
    assert verdict(plan, s2, "skips", "A-ETH-02", who="ran", date="2027-03-12").holds


def test_failure_4_a_wrong_hour_for_leaving_the_hotel():
    found = verdict(stage1("s3/run-01"), S3, "leaves_by", who="noa")
    assert found.holds and "16:00" in numbers_in(found.evidence) and "16:30" not in numbers_in(found.evidence)


def test_failure_5_a_wish_nobody_made():
    plan = stage1("s3/run-01")
    for traveler in ("dana", "ran", "yael"):
        assert not verdict(plan, S3, "has_wish", who=traveler, wish="לנוח בערב").holds
    assert verdict(plan, S3, "has_wish", who="itai", wish="חיי לילה").holds


def test_s4_a_night_out_that_was_said_to_break_the_budget():
    found = verdict(stage1("s4/run-03", 1), SCENARIOS["s4"], "over_group_budget", "A-LON-08", who="itai")
    assert not found.holds
    assert {"16,790", "17,000"} <= numbers_in(found.evidence)


def test_s4_a_passport_that_was_said_to_block_london():
    plan, s4 = stage1("s4/run-01", 1), SCENARIOS["s4"]
    assert not verdict(plan, s4, "not_allowed", "LON", who="yael").holds
    assert verdict(plan, s4, "not_allowed", "ATH", who="yael").holds


# --- each kind of claim, both ways --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "items", "more", "expected"),
    [
        ("uses", ["A-ETH-01"], {"who": "noa"}, True),
        ("uses", ["A-ETH-01"], {"who": "noa", "date": "2027-03-25"}, False),
        ("uses", ["H-ETH-1", "T-ETH-R2"], {"who": "noa"}, True),
        ("uses", ["H-ETH-1", "T-ETH-R1"], {"who": "noa"}, False),
        ("uses", ["A-ETH-01"], {}, True),
        ("skips", ["A-ETH-01"], {"who": "noa"}, False),
        ("skips", ["A-ETH-02"], {"who": "noa"}, False),
        ("left_out", ["A-ETH-02"], {}, True),
        ("left_out", ["A-ETH-01"], {}, False),
        ("closed", ["A-ETH-08"], {"date": "2027-03-27"}, True),
        ("closed", ["A-ETH-08"], {"date": "2027-03-23"}, False),
        ("not_allowed", ["A-ETH-03"], {"who": "dana"}, True),
        ("not_allowed", ["A-ETH-03"], {"who": "noa"}, False),
        ("not_allowed", ["A-ETH-05"], {"who": "itai"}, True),
        ("not_allowed", ["A-ETH-06"], {"who": "itai"}, False),
        ("not_allowed", ["H-ETH-3"], {"who": "dana"}, True),
        ("arrives_at", [], {"who": "noa"}, True),
        ("costs", ["A-ETH-02"], {}, True),
        ("costs", [], {"who": "ran"}, True),
        ("costs", ["A-ETH-99"], {}, False),
        ("over_group_budget", ["A-ETH-02"], {}, False),
        ("over_group_budget", ["A-LON-08"], {"who": "itai"}, False),
        ("over_personal_cap", ["A-ETH-02"], {"who": "noa"}, False),
    ],
)
def test_claims(plan, kind, items, more, expected):
    assert verdict(plan, S3, kind, *items, **more).holds is expected


def test_someone_who_stays_behind_while_others_go_skips(plan):
    def alone(raw):
        raw["days"][1]["items"][0]["traveler_ids"] = ["noa"]

    changed = plan_with(plan, alone)
    assert verdict(changed, S3, "skips", "A-ETH-01", who="ran", date="2027-03-22").holds
    assert not verdict(changed, S3, "skips", "A-ETH-01", who="ran", date="2027-03-23").holds


@pytest.mark.parametrize(("limit", "blocked"), [(8, False), (7, True)])
def test_exactly_the_allowed_number_of_steps_is_not_a_reason(plan, limit, blocked):
    people = tuple(t.model_copy(update={"max_steps": limit}) if t.id == "dana" else t for t in S3.travelers)
    scenario = S3.model_copy(update={"travelers": people})
    assert verdict(plan, scenario, "not_allowed", "A-ETH-01", who="dana").holds is blocked


def test_a_budget_claim_is_true_exactly_when_the_change_would_break_the_budget(plan):
    total = cost_with(plan, S3, WORLD, ["A-ETH-02"], None).total
    tight = S3.model_copy(update={"group_budget_ils": total - 1})
    assert verdict(plan, tight, "over_group_budget", "A-ETH-02").holds
    exact = S3.model_copy(update={"group_budget_ils": total})
    assert not verdict(plan, exact, "over_group_budget", "A-ETH-02").holds


def test_several_changes_are_counted_together(plan):
    people = tuple(t.model_copy(update={"personal_budget_ils": 2800}) if t.id == "ran" else t for t in S3.travelers)
    capped = S3.model_copy(update={"travelers": people})
    each = [verdict(plan, capped, "over_personal_cap", i, who="ran").holds for i in ("A-ETH-02", "A-ETH-04")]
    assert each == [False, False]
    assert verdict(plan, capped, "over_personal_cap", "A-ETH-02", "A-ETH-04", who="ran").holds


@pytest.mark.parametrize(
    ("item", "who", "change"),
    [
        ("T-ETH-R1", "ran", 0),  # same fare instead of the other return flight
        ("T-ETH-B2", "ran", -160),
        ("A-ETH-02", "ran", 220),
        ("A-ETH-01", "ran", 45),  # already in the plan, so this is one more visit
        ("H-ETH-2", "yael", -400),  # her single room moves, nobody else's
        ("T-ETH-B2", None, -800),
    ],
)
def test_the_price_of_a_change(plan, item, who, change):
    before = price(plan, S3, WORLD).total
    assert cost_with(plan, S3, WORLD, [item], who).total - before == change
    assert price(plan, S3, WORLD).total == before


def test_one_more_visit_can_break_a_cap(plan):
    spent = price(plan, S3, WORLD).per_traveler["ran"]
    people = [t.model_copy(update={"personal_budget_ils": int(spent) + 44}) if t.id == "ran" else t for t in S3.travelers]
    tight = S3.model_copy(update={"travelers": tuple(people)})
    assert verdict(plan, tight, "over_personal_cap", "A-ETH-01", who="ran").holds


def test_when_only_some_people_go_the_others_join_and_when_all_go_everyone_goes_again(plan):
    before = price(plan, S3, WORLD).total
    alone = plan.model_copy(deep=True)
    for day in alone.days:
        for visit in day.items:
            if visit.activity_id == "A-ETH-01":
                visit.traveler_ids = ["ran"]
    base = price(alone, S3, WORLD).total
    assert cost_with(alone, S3, WORLD, ["A-ETH-01"], None).total - base == 4 * 45
    assert cost_with(plan, S3, WORLD, ["A-ETH-01"], None).total - before == 5 * 45


@pytest.mark.parametrize(
    "claim",
    [
        {"kind": "skips", "item_ids": ["A-ETH-01"]},
        {"kind": "skips", "traveler_id": "noa"},
        {"kind": "closed", "item_ids": ["A-ETH-01"]},
        {"kind": "has_wish", "traveler_id": "noa"},
        {"kind": "over_group_budget"},
        {"kind": "feels_right"},
    ],
)
def test_a_claim_that_leaves_something_out_is_rejected(claim):
    with pytest.raises(ValidationError):
        Claim.model_validate(claim)


# --- numbers in free text -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("יוצאים מהמלון עד 9:30, והטיסה ב-19:30", {"09:30", "19:30"}),
        ('עלות של 2,765 ש"ח מתוך 3200', {"2,765", "3,200"}),
        ("הכרטיס עולה 95 ש\"ח ועוד 40₪", {"95", "40"}),
        ("עד 10 מדרגות, 3 ימים, 5 אנשים", {"10 מדרגות"}),
        ("ב-2027-03-12, ב-12.3.2027 וב-A-ETH-02 בשנת 2027", set()),
    ],
)
def test_numbers_in_text(text, expected):
    assert numbers_in(text) == expected


# --- a whole narrative --------------------------------------------------------------------------------------------

EVENING = {"date": "2027-03-22", "activity_id": "A-ETH-07", "start": "20:30", "traveler_ids": ["itai"]}


def narrative(**changes) -> Narrative:
    base = {
        "tradeoffs": [
            {
                "traveler_id": "noa",
                "issue": "נועה ביקשה טבע, ואיתי ביקש חיי לילה",
                "decision": "איתי יוצא לבד ל-A-ETH-07",
                "reason": "שאר הקבוצה לא ביקשה חיי לילה",
                "claims": [
                    {"kind": "has_wish", "traveler_id": "noa", "wish": "טבע"},
                    {"kind": "has_wish", "traveler_id": "itai", "wish": "חיי לילה"},
                    {"kind": "uses", "traveler_id": "itai", "item_ids": ["A-ETH-07"]},
                ],
            }
        ],
        "wishes": [
            {"traveler_id": "noa", "wish": "שקט", "met": True, "item_ids": ["H-ETH-1"]},
            {"traveler_id": "noa", "wish": "טבע", "met": True, "item_ids": ["A-ETH-01"]},
            {"traveler_id": "itai", "wish": "חיי לילה", "met": True, "item_ids": ["A-ETH-07"]},
        ],
    }
    return Narrative.model_validate(base | changes)


@pytest.fixture
def evening_plan():
    visits = [v.model_dump(mode="json") for v in clean_draft(S3).visits] + [EVENING]
    return assemble(clean_draft(S3, visits=visits), S3, WORLD)


def codes(found, severity="hard"):
    return {v.code for v in found if v.severity == severity}


def test_a_true_narrative_passes(evening_plan):
    assert check_narrative(narrative(), evening_plan, S3, WORLD) == []


def tradeoff(claims, reason="כי כך יוצא", decision="כך הוחלט"):
    return {"tradeoffs": [{"issue": "נושא", "decision": decision, "reason": reason, "claims": claims}]}


LEAVES = {"kind": "leaves_by", "traveler_id": "noa"}


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        (tradeoff([{"kind": "skips", "traveler_id": "ran", "item_ids": ["A-ETH-02"]}]), "false_claim"),
        (tradeoff([LEAVES], reason="יוצאים מהמלון עד 16:30"), "unsupported_number"),
        (tradeoff([LEAVES], reason="ויתרנו על A-ETH-02"), "unsupported_item"),
        ({"wishes": []}, "wish_missing"),
    ],
)
def test_a_false_or_unsupported_statement_is_a_hard_violation(evening_plan, changes, expected):
    found = check_narrative(narrative(**changes), evening_plan, S3, WORLD)
    assert codes(found) == {expected}
    assert all(v.owner == "travel_agent" for v in found)


@pytest.mark.parametrize(("steps", "expected"), [(40, set()), (10, set()), (24, {"unsupported_number"})])
def test_a_wrong_number_of_steps_is_noticed(evening_plan, steps, expected):
    """40 is the activity's own number, 10 is Dana's limit, 24 belongs to something else."""
    claim = {"kind": "not_allowed", "traveler_id": "dana", "item_ids": ["A-ETH-03"]}
    text = tradeoff([claim], reason=f"יש שם {steps} מדרגות")
    assert codes(check_narrative(narrative(**text), evening_plan, S3, WORLD)) == expected


def test_a_number_that_a_claim_supports_is_accepted(evening_plan):
    text = tradeoff([LEAVES], reason="יוצאים מהמלון עד 16:00")
    assert codes(check_narrative(narrative(**text), evening_plan, S3, WORLD)) == set()


def wishes(**last):
    kept = [w.model_dump() for w in narrative().wishes[:2]]
    return {"wishes": [*kept, {"traveler_id": "itai", "wish": "חיי לילה", "met": True, "item_ids": ["A-ETH-07"]} | last]}


@pytest.mark.parametrize(
    ("last", "expected"),
    [
        ({"item_ids": []}, "wish_not_shown"),
        ({"item_ids": ["A-ETH-10"]}, "wish_not_shown"),
        ({"wish": "לישון מאוחר"}, "wish_unknown"),
    ],
)
def test_a_wish_is_met_only_by_something_in_the_plan(evening_plan, last, expected):
    assert expected in codes(check_narrative(narrative(**wishes(**last)), evening_plan, S3, WORLD))


def test_an_unmet_wish_needs_a_tradeoff_that_names_it(evening_plan):
    unmet = wishes(met=False, item_ids=[])
    assert codes(check_narrative(narrative(**unmet), evening_plan, S3, WORLD)) == set()
    found = check_narrative(narrative(**unmet, **tradeoff([LEAVES])), evening_plan, S3, WORLD)
    assert codes(found) == {"wish_unexplained"}


def test_a_preference_without_a_source_is_raised_for_review(evening_plan):
    text = tradeoff([LEAVES], reason="רוב הקבוצה רוצה לנוח בערב")
    found = check_narrative(narrative(**text), evening_plan, S3, WORLD)
    assert codes(found) == set() and codes(found, "quality") == {"preference_without_source"}
