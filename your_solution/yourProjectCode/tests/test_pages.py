"""A page for each traveler: every line says where it came from, and nobody reads somebody else's private details."""

import copy
import json
from fractions import Fraction

import pytest

from trip_quest import cli
from trip_quest.baseline import PACKAGE, SOLUTION
from trip_quest.config import EVALUATION
from trip_quest.models import TripPlan
from trip_quest.pages import group_message, known_sources, render, traveler_page
from trip_quest.rules import money, price
from trip_quest.world import World, scenario_from

WORLD = World.load(PACKAGE / "data")
RUNS = EVALUATION / "team_runs" / "claude-sonnet-5-6"
SOLVED = ("s1", "s2", "s3")


def answer(name):
    scenario = scenario_from(json.loads((PACKAGE / "scenarios" / f"{name}.json").read_text("utf-8")))
    folder = RUNS / name / "run-01"
    messages = [json.loads(line) for line in (folder / "messages.jsonl").read_text("utf-8").splitlines()]
    return json.loads((folder / "trip_plan.json").read_text("utf-8")), scenario, messages


def page(name, traveler, plan=None):
    saved, scenario, messages = answer(name)
    return traveler_page(traveler, plan or saved, scenario, WORLD, messages)


def lines(p):
    return [line for section in p.sections.values() for line in section]


@pytest.mark.parametrize("name", SOLVED)
def test_every_line_has_a_source_and_every_source_exists(name):
    _, scenario, messages = answer(name)
    known = known_sources(scenario, WORLD, messages)
    for t in scenario.travelers:
        found = lines(page(name, t.id))
        assert found and all(line.sources for line in found)
        assert {s for line in found for s in line.sources} <= known


@pytest.mark.parametrize("name", SOLVED)
def test_the_costs_on_a_page_add_up_and_the_pages_add_up_to_the_plan(name):
    plan, scenario, _ = answer(name)
    cost = price(TripPlan.model_validate(plan), scenario, WORLD)
    pages = {t.id: page(name, t.id) for t in scenario.travelers}
    for traveler, p in pages.items():
        assert sum((c for _, c in p.costs), Fraction(0)) == p.total == cost.per_traveler[traveler]
    assert sum(p.total for p in pages.values()) == plan["budget"]["total"]


def test_everything_the_traveler_does_is_there_and_what_the_others_do_without_them_too():
    text = render(page("s2", "dana"))
    received, without = text.split("## בלעדיך")
    received = received.split("## מה הוחלט")[0]
    assert "[A-ETH-04]" in received and "[A-ETH-03]" not in received
    assert "[A-ETH-03]" in without.split("##")[0]


def test_a_wish_shows_what_answers_it_and_a_reason_shows_who_approved_it():
    p = page("s2", "itai")
    wishes = p.sections["מה ביקשת"]
    assert any("חיי לילה" in w.text and "A-ETH-07" in w.sources and "itai.wishes" in w.sources for w in wishes)
    assert all("message:6" in reason.sources for reason in p.sections["מה הוחלט ולמה"])


def test_a_reason_that_nobody_approved_is_left_out_and_the_page_says_so():
    plan = copy.deepcopy(answer("s2")[0])
    plan["tradeoffs"].append({"traveler_id": "dana", "issue": "x", "decision": "דנה תשלם על כולם", "reason": "y"})
    p = page("s2", "dana", plan)
    assert "תשלם על כולם" not in render(p) and "הושמט" in render(p)
    assert not page("s2", "dana").omitted


def test_a_private_detail_of_somebody_else_is_left_out_and_the_page_says_so():
    itai, ran = render(page("s2", "itai")), render(page("s2", "ran"))
    assert "התקרה האישית" not in itai and "3,200" not in itai and "הושמט" in itai
    assert money(3200) in ran


@pytest.mark.parametrize("name", SOLVED)
def test_only_the_owner_reads_about_a_personal_cap_or_a_passport(name):
    _, scenario, _ = answer(name)
    for reader in scenario.travelers:
        text = render(page(name, reader.id))
        for t in scenario.travelers:
            if t.id != reader.id:
                assert str(t.passport_expires) not in text
                assert t.personal_budget_ils is None or money(t.personal_budget_ils) not in text


@pytest.mark.parametrize("name", SOLVED)
def test_the_group_message_has_the_plan_and_no_money_or_personal_limits(name):
    plan, scenario, _ = answer(name)
    text = group_message(plan, scenario, WORLD)
    for day in plan["days"]:
        for item in day["items"]:
            assert WORLD.activities[item["activity_id"]].name in text
    for place in (*WORLD.activities.values(), *WORLD.hotels.values()):  # a restaurant may be called vegetarian
        text = text.replace(place.name, "")
    for word in ("ש\"ח", "תקר", "דרכון", "מדרגות", "צמחוני", *(str(t.passport_expires) for t in scenario.travelers)):
        assert word not in text


def test_abroad_the_page_says_what_to_arrange_before_the_trip():
    question = json.loads((RUNS / "s4" / "run-01" / "open_question.json").read_text("utf-8"))
    plans = {a["plan"]["destination"]: a["plan"] | {"status": "feasible"} for a in question["alternatives"]}
    _, scenario, messages = answer("s4")
    london = traveler_page("dana", plans["LON"], scenario, WORLD, messages).sections["לפני הנסיעה"]
    assert any("DOC-UK-ETA" in line.sources for line in london)
    athens = traveler_page("yael", plans["ATH"], scenario, WORLD, messages).sections["לפני הנסיעה"]
    assert any("לחדש" in line.text and "2027-06-11" in line.text for line in athens)


def test_the_command_writes_five_pages_and_a_message_for_the_published_answer(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "PAGES", tmp_path)
    assert cli.main(["pages", "s1", "s2", "s3"]) == 0
    for name in SOLVED:
        names = {p.name for p in (tmp_path / name).iterdir()}
        assert names == {"noa.md", "dana.md", "itai.md", "ran.md", "yael.md", "group.md"}


def test_the_command_refuses_a_trip_without_a_plan(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "PAGES", tmp_path)
    assert cli.main(["pages", "s4"]) == 1
    assert "s4" in capsys.readouterr().err


def test_the_saved_pages_are_what_the_code_writes_now(tmp_path, monkeypatch):
    saved = cli.PAGES
    monkeypatch.setattr(cli, "PAGES", tmp_path)
    cli.main(["pages", *SOLVED])
    for new in tmp_path.rglob("*.md"):
        assert (saved / new.relative_to(tmp_path)).read_text("utf-8") == new.read_text("utf-8")


def test_the_published_plans_are_the_ones_the_pages_describe():
    for name in SOLVED:
        published = json.loads((SOLUTION / "outputs" / f"trip_plan_{name}.json").read_text("utf-8"))
        assert published == answer(name)[0]
