"""Noa answers the open question, and the system goes on from there."""

import asyncio
import copy
import json

import pytest
from team import Script, approve, proposal

from trip_quest.analysis import official, world
from trip_quest.baseline import PACKAGE
from trip_quest.config import EVALUATION
from trip_quest.decision import (
    Change,
    apply_changes,
    choose,
    describe,
    kept,
    plan_after,
    read_answer,
)
from trip_quest.world import World

WORLD = World.load(PACKAGE / "data")
RAW = json.loads((PACKAGE / "scenarios" / "s4.json").read_text("utf-8"))
QUESTION = json.loads((EVALUATION / "team_runs/claude-sonnet-5-6/s4/run-01/open_question.json").read_text("utf-8"))


def passes(plan, raw):
    return official().check_trip_plan(world(), raw, copy.deepcopy(plan))[0] == []


# --- a choice by number ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("n", [1, 2, 3])
def test_every_alternative_she_was_offered_becomes_a_final_plan(n):
    decision = choose(QUESTION, n, RAW, WORLD)
    offered = QUESTION["alternatives"][n - 1]["plan"]
    assert decision.status == "feasible" and decision.plan["status"] == "feasible"
    assert "relaxes" not in decision.plan and decision.plan["days"] == offered["days"]
    assert passes(decision.plan, decision.raw) and not passes(decision.plan, RAW)


def test_only_what_she_gave_up_is_released():
    raw = choose(QUESTION, 3, RAW, WORLD).raw
    assert raw["group_budget_ils"] == 23540 and raw["abroad_only"] and raw["travelers"] == RAW["travelers"]
    home = choose(QUESTION, 2, RAW, WORLD).raw
    assert home == RAW | {"abroad_only": False}


def test_a_plan_that_breaks_something_else_is_not_accepted():
    broken = copy.deepcopy(QUESTION)
    broken["alternatives"][1]["plan"]["transport"][0]["traveler_ids"].remove("dana")
    decision = choose(broken, 2, RAW, WORLD)
    assert decision.status == "refused" and decision.plan is None and decision.problems


def test_a_renewed_passport_stays_a_condition():
    decision = choose(QUESTION, 1, RAW, WORLD)
    assert len(decision.conditions) == 1
    assert "יעל" in decision.conditions[0] and "2027-06-11" in decision.conditions[0]
    assert choose(QUESTION, 2, RAW, WORLD).conditions == []


def test_there_is_no_fourth_alternative():
    with pytest.raises(ValueError, match="1, 2, 3"):
        choose(QUESTION, 4, RAW, WORLD)


# --- changes from a closed list --------------------------------------------------------------------------------------


def test_each_change_touches_one_thing():
    for change, expected in [
        (Change(kind="group_budget", amount=20000), {"group_budget_ils": 20000}),
        (Change(kind="allow_israel"), {"abroad_only": False}),
    ]:
        assert apply_changes(RAW, [change]) == RAW | expected
    without = apply_changes(RAW, [Change(kind="leave_out", traveler_id="yael")])
    assert [t["id"] for t in without["travelers"]] == ["noa", "dana", "itai", "ran"]
    richer = apply_changes(RAW, [Change(kind="personal_budget", traveler_id="ran", amount=6000)])
    assert {t["id"]: t["personal_budget_ils"] for t in richer["travelers"]}["ran"] == 6000
    later = apply_changes(RAW, [Change(kind="dates", start_date="2027-04-04", end_date="2027-04-08")])
    assert later["trip"] | {"note": ""} == RAW["trip"] | {"start_date": "2027-04-04", "end_date": "2027-04-08", "note": ""}
    assert RAW["trip"]["start_date"] == "2027-03-07"  # the scenario itself is never changed


def test_a_change_without_its_details_is_refused():
    for bad in ({"kind": "group_budget"}, {"kind": "leave_out"}, {"kind": "dates", "start_date": "2027-04-04"}):
        with pytest.raises(ValueError):
            Change(**bad)


def test_the_translation_is_shown_to_her_in_words_written_by_code():
    shown = describe([Change(kind="group_budget", amount=20000), Change(kind="passport_renewed", traveler_id="yael")], RAW)
    assert "17,000" in shown[0] and "20,000" in shown[0]
    assert "יעל" in shown[1]


# --- an answer in her own words --------------------------------------------------------------------------------------


def understand(tmp_path, text, *readings):
    script = Script(travel_agent=list(readings))
    reading = asyncio.run(read_answer(text, QUESTION, RAW, tmp_path / "reading", script.connect, facts={}))
    return reading, script


def test_her_words_become_changes_and_nothing_is_planned_yet(tmp_path):
    answer = {"changes": [{"kind": "group_budget", "amount": 20000}], "not_covered": ""}
    reading, script = understand(tmp_path, "אפשר להגיע עד 20,000", answer)
    assert reading.changes == [Change(kind="group_budget", amount=20000)] and script.order == ["travel_agent"]
    prompt = script.prompts("travel_agent")[0]
    assert "אפשר להגיע עד 20,000" in prompt and QUESTION["question"] in prompt and "[yael]" in prompt


def test_a_number_she_never_said_goes_back(tmp_path):
    invented = {"changes": [{"kind": "group_budget", "amount": 25000}], "not_covered": ""}
    said = {"changes": [{"kind": "group_budget", "amount": 20000}], "not_covered": ""}
    reading, script = understand(tmp_path, "אפשר עד 20,000 ש\"ח", invented, said)
    assert reading.changes[0].amount == 20000 and "25,000" in str(script.seen["travel_agent"][1])


def test_an_amount_can_be_added_to_the_budget_or_taken_from_an_alternative(tmp_path):
    for text, amount in [("תוסיפו 500 ש\"ח", 17500), ("בסדר, מאשרת את לונדון", 23540)]:
        folder = tmp_path / str(amount)
        reading, _ = understand(folder, text, {"changes": [{"kind": "group_budget", "amount": amount}], "not_covered": ""})
        assert reading.changes[0].amount == amount


def test_a_stranger_is_not_accepted_as_a_traveler(tmp_path):
    wrong = {"changes": [{"kind": "leave_out", "traveler_id": "moshe"}], "not_covered": ""}
    none = {"changes": [], "not_covered": "משה לא ברשימה"}
    reading, script = understand(tmp_path, "בלי משה", wrong, none)
    assert reading.changes == [] and reading.not_covered and len(script.seen["travel_agent"]) == 2


# --- planning again --------------------------------------------------------------------------------------------------


def after(tmp_path, changes, **answers):
    script = Script(**answers)
    folder = tmp_path / "after"
    return asyncio.run(plan_after(changes, RAW, WORLD, folder, script.connect, facts={})), script


def test_a_change_that_opens_a_destination_ends_with_a_plan_the_whole_team_checked(tmp_path):
    from trip_quest.world import scenario_from

    changes = [Change(kind="allow_israel")]
    scenario = scenario_from(apply_changes(RAW, changes))
    choice = {"destination": "ETH", "fixed_cost_cap": 12000, "brief": "שקט", "reason": "היעד הפתוח היחיד"}
    decision, script = after(
        tmp_path, changes, travel_agent=[choice], planner=[proposal(scenario, WORLD, "ETH")], auditor=[approve]
    )
    assert decision.status == "feasible" and script.order == ["travel_agent", "planner", "auditor"]
    assert passes(decision.plan, decision.raw)


def test_a_change_that_is_not_enough_ends_with_a_new_question(tmp_path):
    from trip_quest.travel_agent import options_from
    from trip_quest.feasibility import relaxation_options
    from trip_quest.world import scenario_from

    changes = [Change(kind="group_budget", amount=17500)]
    scenario = scenario_from(apply_changes(RAW, changes))
    options = options_from(relaxation_options(scenario, WORLD))
    chosen = {o.relaxes: o for o in reversed(options) if o.destination != "ATH" or o.relaxes == "passport"}
    ways = [chosen["budget"], chosen["passport"], chosen["abroad_only"]]
    offers = [
        {"option": o.id, "fixed_cost_cap": max(o.screening.floor_total, 1), "brief": "שקט", "reason": "ויתור אחר"} for o in ways
    ]
    question = {"question": "לונדון, אתונה או אילת: על מה לוותר?"}
    decision, script = after(
        tmp_path,
        changes,
        travel_agent=[{"offers": offers}, question],
        planner=[proposal(scenario, WORLD, o.destination) for o in ways],
        auditor=[approve] * 4,
    )
    assert decision.status == "infeasible" and decision.plan["question_for_human"] == question["question"]
    assert len(decision.plan["alternatives"]) == 3 and not script.unused


def test_a_decision_is_saved_with_her_words_and_the_question_it_answers(tmp_path):
    decision = choose(QUESTION, 2, RAW, WORLD)
    folder = decision.save(tmp_path / "decision", answer="2", question=QUESTION)
    saved = json.loads((folder / "decision.json").read_text("utf-8"))
    assert saved["answer"] == "2" and saved["status"] == "feasible" and saved["question"] == QUESTION["question"]
    assert json.loads((folder / "trip_plan.json").read_text("utf-8")) == decision.plan
    with pytest.raises(FileExistsError):
        decision.save(tmp_path / "decision", answer="3", question=QUESTION)


def test_what_she_did_not_change_is_said_to_stay():
    lines = kept([Change(kind="group_budget", amount=24000)], RAW)
    assert lines == [
        "כולם נוסעים",
        'היעד בחו"ל',
        "אף אחד לא מחדש דרכון",
        "התקרה האישית של רן: 4,500 ש\"ח",
        "התאריכים: 2027-03-07 עד 2027-03-11",
    ]


def test_what_she_did_change_is_not_said_to_stay():
    changes = [Change(kind="allow_israel"), Change(kind="passport_renewed", traveler_id="yael")]
    changes += [Change(kind="leave_out", traveler_id="ran")]
    lines = kept(changes, RAW)
    assert lines == ["תקציב הקבוצה: 17,000 ש\"ח", "אף אחד אחר לא מחדש דרכון", "התאריכים: 2027-03-07 עד 2027-03-11"]
