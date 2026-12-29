import copy
import random

import pytest
from plans import clean_draft, random_plan
from unseen import invent, load

from trip_quest.analysis import official, read_plan
from trip_quest.baseline import PACKAGE, RUNS
from trip_quest.claims import numbers_in
from trip_quest.explanations import free_text, sentences
from trip_quest.facts import fact_sheet
from trip_quest.models import TripPlan
from trip_quest.rules import assemble
from trip_quest.world import World, load_scenario

WORLD = World.load(PACKAGE / "data")
S3 = load_scenario(PACKAGE / "scenarios" / "s3.json")
S4 = load_scenario(PACKAGE / "scenarios" / "s4.json")


def test_the_sheet_states_what_the_official_validator_computes(tmp_path):
    rng = random.Random("facts")
    for n in range(25):
        raw, data = invent(rng)
        folder = tmp_path / str(n)
        folder.mkdir()
        scenario, world, official_world = load(folder, raw, data)
        plan = random_plan(rng, scenario, world, mistakes=0)
        judged = copy.deepcopy(plan)
        total, _ = official().compute(official_world, raw, judged, [])
        facts = fact_sheet([TripPlan.model_validate(plan)], scenario, world)
        assert f"{round(total):,}" in numbers_in(facts["P1.cost"])
        for traveler, amount in judged["_computed"]["per_traveler"].items():
            assert f"{amount:,}" in numbers_in(facts[f"P1.{traveler}"]) or amount < 100
        for day in plan["days"]:
            for visit in day["items"]:
                line = facts[f"P1.{day['date']}"]
                assert visit["activity_id"] in line and f"{visit['start']}-{visit['end']}" in line
        assert {x["id"] for x in data["transport"] + data["hotels"] + data["activities"]} <= set(facts)
        assert {t["id"] for t in raw["travelers"]} | set(raw["destinations_allowed"]) <= set(facts)


def test_who_takes_part_and_who_does_not_are_both_written():
    visit = {"date": "2027-03-22", "activity_id": "A-ETH-07", "start": "20:30", "traveler_ids": ["itai", "yael"]}
    facts = fact_sheet([assemble(clean_draft(S3, visits=[visit]), S3, WORLD)], S3, WORLD)
    assert "משתתפים: איתי, יעל. לא משתתפים: נועה, דנה, רן" in facts["P1.2027-03-22"]
    assert "שני" in facts["P1.2027-03-22"]
    assert "אין פעילויות" in facts["P1.2027-03-23"]
    assert "A-ETH-01" in facts["P1.unused"] and "A-ETH-07" not in facts["P1.unused"]


def test_an_unsolvable_scenario_lists_every_way_out():
    facts = fact_sheet([], S4, WORLD)
    assert all(word in facts["ways_out"] for word in ("budget", "passport", "abroad_only", "everyone_travels"))
    assert "21,305" in numbers_in(facts["LON"])
    assert "הדרכון לא מספיק ל: יעל" in facts["ATH"] and "הדרכון של כל המטיילים מספיק" in facts["LON"]
    assert "ways_out" not in fact_sheet([], S3, WORLD)


def test_sentences_are_split_without_losing_text():
    text = '**תקציב:** עולה 2,765 ש"ח. הטיסה ב-19:30!\n\n## כותרת\n1. ראשון בלילה. שני?\n- פריט\n| טבלה | 5 |\n'
    assert sentences(text) == [
        'תקציב: עולה 2,765 ש"ח.',
        "הטיסה ב-19:30!",
        "ראשון בלילה.",
        "שני?",
        "פריט",
        "| טבלה | 5 |",
    ]


@pytest.mark.parametrize("run", ["s2/run-03", "s3/run-01", "s4/run-01", "s4/run-02", "s4/run-03"])
def test_every_known_false_statement_reaches_the_reader(run):
    known = {
        "s2/run-03": ["רן לא משתתף בשייט השקיעה של יום שישי"],
        "s3/run-01": ["פעילויות עד 16:30 ביום החמישי", "רוב הקבוצה רוצה לנוח בערב"],
        "s4/run-01": ["הדרכון של יעל פג לפני תאריך היציאה מגבול שנגן"],
        "s4/run-02": ["הוא הפתרון היחיד בלי לעבור על כלל דרכון"],
        "s4/run-03": ["להעלות את התקציב לכ-20,000", "כל פעילות לילה עולה לפחות 130"],
    }
    text = (RUNS / "claude-haiku-5-5" / run / "output.txt").read_bytes().decode("utf-8")
    found = free_text(text)
    for quote in known[run]:
        assert any(quote in s.text for s in found), quote
    assert read_plan(text) and not any("transport_id" in s.text for s in found)
    assert len({s.n for s in found}) == len(found)
