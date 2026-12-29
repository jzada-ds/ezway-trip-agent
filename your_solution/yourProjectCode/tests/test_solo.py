"""One agent with everything the team has: its data, its tools, its code checks and its rounds. No roles, no veto."""

import asyncio
import json

import pytest
from plans import bare_narrative
from team import CUT, Script, prompt_of, proposal
from test_orchestrator import BUDGET, HOME, QUESTION, RENEW, WORLD, S, option_ids

from trip_quest import analysis
from trip_quest.answers import NotReady, official_verdict, publish_answer
from trip_quest.planner import PlanTask, planner_facts
from trip_quest.solo import Solo, solo_agent, solo_task
from trip_quest.stage3 import settings_for


def run(tmp_path, *answers, name="s3", scenario=None):
    script = Script(solo=list(answers))
    solo = Solo(scenario or S[name], WORLD, tmp_path / "run", script.connect, facts={"model": "scripted"})
    return asyncio.run(solo.run()), script, tmp_path / "run"


def good(destination="ETH", scenario=S["s3"], **changes):
    return proposal(scenario, WORLD, destination, **changes)


def alternatives(*wanted, question=QUESTION["question"], change=None):
    """One full proposal for each way out, under the id that the agent was shown."""

    def answer(messages):
        ids = option_ids(prompt_of(messages))
        places = {BUDGET: "LON", RENEW: "ATH", HOME: "ETH"}
        offers = [{"option": ids[key], **proposal(S["s4"], WORLD, places[key])} for key in wanted]
        if change:
            change(offers)
        return {"alternatives": offers, "question": question}

    return answer


def test_a_first_answer_that_holds(tmp_path):
    result, script, folder = run(tmp_path, good())
    assert result.status == "feasible" and not script.unused
    assert result.report["rounds"] == {"ETH": 1} and result.report["usage"]["requests"] == 1
    assert result.plan["destination"] == "ETH" and result.plan["scenario_id"] == "s3"
    raw = analysis.load_scenario("s3")
    assert analysis.check(result.plan, raw)[0] == []
    assert official_verdict(result, raw)["failures"] == []
    assert json.loads((folder / "trip_plan.json").read_text("utf-8")) == result.plan


def test_there_is_no_trace_and_it_can_not_be_published_as_a_team(tmp_path):
    result, _, folder = run(tmp_path, good())
    assert result.trace is None and not (folder / "trace.json").exists()
    with pytest.raises(NotReady, match="trace"):
        publish_answer(result, analysis.load_scenario("s3"), tmp_path)


def test_it_is_shown_everything_the_team_is_shown(tmp_path):
    _, script, _ = run(tmp_path, good())
    (prompt,) = script.prompts("solo")
    for destination in ("ETH", "LON"):
        for fact in planner_facts(PlanTask(S["s3"], WORLD, destination)).values():
            assert fact in prompt
    assert "2027-06-25" in prompt  # why Athens is closed
    assert "[A-ATH-01]" not in prompt


def test_it_has_the_tools_of_the_whole_team():
    task = solo_task(S["s3"], WORLD)
    names = {name for toolset in solo_agent(task).toolsets for name in getattr(toolset, "tools", {})}
    assert names == {"quote_draft", "what_if"}


def test_it_has_the_room_of_the_largest_agent_in_the_team(tmp_path):
    assert settings_for("solo") == settings_for("planner")
    _, script, _ = run(tmp_path, good())
    assert script.limits["solo"] == [settings_for("planner")["max_tokens"]]


def test_three_plans_in_one_answer_get_the_most_the_model_can_write(tmp_path):
    _, script, _ = run(tmp_path, alternatives(BUDGET, RENEW, HOME), name="s4")
    assert script.limits["solo"] == [128_000]


def test_a_destination_that_code_ruled_out_can_not_be_chosen(tmp_path):
    result, script, _ = run(tmp_path, good("ATH"), good())
    assert result.plan["destination"] == "ETH" and len(script.seen["solo"]) == 2
    assert result.report["rounds"] == {"ETH": 1}  # a slip in the form is not a round


def test_a_broken_rule_comes_back_with_the_evidence(tmp_path):
    closed = [{"date": "2027-03-25", "activity_id": "A-ETH-01", "start": "05:00", "traveler_ids": ["noa"]}]
    result, script, _ = run(tmp_path, good(visits=closed), good())
    assert result.status == "feasible" and result.report["rounds"] == {"ETH": 2}
    assert result.report["plan_changed_after_check"]
    second = script.prompts("solo")[1]
    assert "A-ETH-01" in second and "ההצעה הקודמת שלך (סבב 1)" in second and "# למה היא נפסלה" in second


def test_a_false_claim_comes_back_like_a_broken_rule(tmp_path):
    wrong = bare_narrative(S["s3"])
    wrong["tradeoffs"][0]["claims"].append({"kind": "uses", "traveler_id": "noa", "item_ids": ["A-ETH-02"]})
    result, script, _ = run(tmp_path, good() | {"narrative": wrong}, good())
    assert result.report["rounds"] == {"ETH": 2} and not result.report["plan_changed_after_check"]
    assert "A-ETH-02" in script.prompts("solo")[1].split("# למה היא נפסלה")[1]


def test_three_rounds_and_no_more(tmp_path):
    closed = [{"date": "2027-03-25", "activity_id": "A-ETH-01", "start": "05:00", "traveler_ids": ["noa"]}]
    result, script, folder = run(tmp_path, *[good(visits=closed)] * 4)
    assert result.status == "unresolved" and result.plan is None
    assert len(script.seen["solo"]) == 3 and not (folder / "trip_plan.json").exists()


def test_a_cut_answer_gets_the_same_one_more_try(tmp_path):
    result, _, _ = run(tmp_path, CUT, good())
    assert result.status == "feasible" and result.report["cut_answers"] == 1


# --- a trip that can't work ----------------------------------------------------------------------------------------


def test_an_impossible_trip_ends_with_alternatives_and_one_question(tmp_path):
    result, script, _ = run(tmp_path, alternatives(BUDGET, RENEW, HOME), name="s4")
    assert result.status == "infeasible" and not script.unused
    assert official_verdict(result, analysis.load_scenario("s4"))["failures"] == []
    assert [a["relaxes"] for a in result.plan["alternatives"]] == [["budget"], ["passport"], ["abroad_only"]]
    assert result.plan["question_for_human"] == QUESTION["question"]
    # Code says what is given up, with the same words it uses for the team.
    assert "21,305" in result.plan["alternatives"][0]["tradeoffs"][0]["decision"]


def test_one_broken_alternative_brings_the_whole_answer_back(tmp_path):
    closed = [{"date": "2027-03-11", "activity_id": "A-ETH-01", "start": "05:00", "traveler_ids": ["noa"]}]

    def break_the_last(offers):
        offers[-1]["draft"]["visits"] = closed

    result, script, _ = run(
        tmp_path, alternatives(BUDGET, RENEW, HOME, change=break_the_last), alternatives(BUDGET, HOME), name="s4"
    )
    # The broken one may be fixed or dropped, as long as two are left.
    assert result.status == "infeasible" and len(result.plan["alternatives"]) == 2
    assert 'אילת, בלי הדרישה לחו"ל: ' in script.prompts("solo")[1].split("# למה היא נפסלה")[1]


@pytest.mark.parametrize(
    "bad",
    [
        alternatives(HOME),
        alternatives(HOME, HOME, BUDGET),
        alternatives(BUDGET, RENEW, HOME, question="על מה מוותרים?"),
        alternatives(BUDGET, RENEW, HOME, question=QUESTION["question"][:-1] + " ב-12,345 שקל?"),
        alternatives(BUDGET, RENEW, HOME, change=lambda offers: offers[0].update(option="O99")),
        alternatives(BUDGET, RENEW, HOME, change=lambda o: o[0]["draft"].update(o[2]["draft"])),
    ],
    ids=["one alternative", "the same one twice", "names no place", "made-up number", "unknown option", "wrong place"],
)
def test_an_unusable_answer_is_asked_for_again_without_costing_a_round(tmp_path, bad):
    result, script, _ = run(tmp_path, bad, alternatives(BUDGET, RENEW, HOME), name="s4")
    assert result.status == "infeasible" and len(script.seen["solo"]) == 2
    assert set(result.report["rounds"].values()) == {1}


def test_no_answer_is_asked_for_when_there_are_not_enough_ways_out(tmp_path):
    poor = S["s4"].model_copy(update={"group_budget_ils": 100, "destinations_allowed": ("LON",)})
    result, script, _ = run(tmp_path, name="s4", scenario=poor)
    assert result.status == "unresolved" and not script.seen
