import asyncio
import hashlib
import json
import re

import pytest
from pydantic_ai import UnexpectedModelBehavior
from pydantic_ai.exceptions import ModelRateLimitError, ModelServerError
from team import CUT, Script, approve, prompt_of, proposal, reject

from trip_quest import analysis
from trip_quest.baseline import PACKAGE
from trip_quest.models import Scenario
from trip_quest.orchestrator import Team
from trip_quest.world import World, load_scenario

WORLD = World.load(PACKAGE / "data")
S = {n: load_scenario(PACKAGE / "scenarios" / f"{n}.json") for n in ("s1", "s2", "s3", "s4")}
EILAT = {"destination": "ETH", "fixed_cost_cap": 12000, "brief": "מקום שקט לנועה", "reason": "יש מלון שקט בלי מדרגות"}
LONDON = EILAT | {"destination": "LON", "fixed_cost_cap": 25000}
REPLAN = {"change": "plan", "request": "להחליף את הפעילות הסגורה", "reason": "ההפרה היא בתוכנית עצמה"}
REWORD = {"change": "reasons", "request": "לתקן את הניסוח", "reason": "ההחלטה עומדת גם בלי הטעות"}
CLOSED = [{"date": "2027-03-25", "activity_id": "A-ETH-01", "start": "05:00", "traveler_ids": ["noa"]}]


def run(tmp_path, script, name="s3", scenario=None):
    team = Team(scenario or S[name], WORLD, tmp_path / "run", script.connect, facts={"model": "scripted"})
    result = asyncio.run(team.run())
    return result, team, tmp_path / "run"


def steps(result):
    return [(e["agent"], e["action"], e["round"]) for e in result.trace]


def read(path):
    return json.loads(path.read_text("utf-8"))


# --- a trip that works ---------------------------------------------------------------------------------------------


def test_a_first_proposal_that_holds(tmp_path):
    script = Script(travel_agent=[EILAT], planner=[proposal(S["s3"], WORLD, "ETH")], auditor=[approve])
    result, _, folder = run(tmp_path, script)
    assert result.status == "feasible" and not script.unused
    assert steps(result) == [
        ("travel_agent", "propose", 1),  # every allowed destination
        ("auditor", "veto", 1),  # one of them can't be used
        ("travel_agent", "propose", 1),  # the choice and its budget
        ("planner", "propose", 1),
        ("travel_agent", "propose", 1),  # to the auditor
        ("auditor", "approve", 1),
        ("travel_agent", "approve", 1),
    ]
    assert "דרכון" in result.trace[1]["summary"]
    raw = analysis.load_scenario("s3")
    assert analysis.check(result.plan, raw)[0] == []
    assert analysis.official().check_trace(result.trace, raw, "feasible") == ([], [])
    assert read(folder / "trip_plan.json") == result.plan and read(folder / "trace.json") == result.trace
    assert "relaxes" not in result.plan and result.plan["scenario_id"] == "s3"


def test_the_budget_is_set_before_anything_is_booked(tmp_path):
    script = Script(travel_agent=[EILAT], planner=[proposal(S["s3"], WORLD, "ETH")], auditor=[approve])
    run(tmp_path, script)
    assert script.order == ["travel_agent", "planner", "auditor"]
    (prompt,) = script.prompts("planner")
    assert "12,000" in prompt and "מקום שקט לנועה" in prompt
    assert "המארגנת לא מכירה את המסגרת" in prompt  # so the reasons can't lean on it
    assert "דרכון" not in prompt


def test_the_travel_agent_is_told_how_to_name_a_destination(tmp_path):
    script = Script(travel_agent=[EILAT], planner=[proposal(S["s3"], WORLD, "ETH")], auditor=[approve])
    run(tmp_path, script)
    (prompt,) = script.prompts("travel_agent")
    assert "`destination` הוא הקוד בסוגריים: ETH, LON" in prompt


def test_a_destination_that_was_vetoed_can_not_be_chosen(tmp_path):
    script = Script(
        travel_agent=[EILAT | {"destination": "ATH"}, EILAT | {"fixed_cost_cap": 10}, EILAT],
        planner=[proposal(S["s3"], WORLD, "ETH")],
        auditor=[approve],
    )
    result, _, _ = run(tmp_path, script)
    assert result.status == "feasible" and result.plan["destination"] == "ETH"
    assert len(script.seen["travel_agent"]) == 3


# --- an answer that ran out of room -----------------------------------------------------------------------------------


def test_a_cut_answer_is_asked_for_once_more_and_counted(tmp_path):
    script = Script(travel_agent=[EILAT], planner=[CUT, proposal(S["s3"], WORLD, "ETH")], auditor=[approve])
    result, _, folder = run(tmp_path, script)
    assert result.status == "feasible" and result.report["rounds"] == {"ETH": 1}
    first, second = script.prompts("planner")
    assert first == second
    assert result.report["cut_answers"] == 1 and result.report["usage"]["requests"] == 4
    assert [p.name for p in sorted((folder / "calls").iterdir())][1:3] == ["02-planner-round-1", "03-planner-round-1"]
    assert read(folder / "calls" / "02-planner-round-1" / "error.json")["type"] == "OutputTokenLimitExceeded"


def test_a_second_cut_answer_stops_the_run(tmp_path):
    script = Script(travel_agent=[EILAT], planner=[CUT, CUT])
    with pytest.raises(UnexpectedModelBehavior):
        run(tmp_path, script)
    saved = read(tmp_path / "run" / "result.json")
    assert saved["status"] == "failed" and saved["cut_answers"] == 2


def test_an_answer_lost_to_a_server_error_is_asked_for_once_more_and_counted(tmp_path):
    lost = ModelServerError("scripted", "empty answer")
    script = Script(travel_agent=[EILAT], planner=[lost, proposal(S["s3"], WORLD, "ETH")], auditor=[approve])
    result, _, folder = run(tmp_path, script)
    assert result.status == "feasible" and result.report["rounds"] == {"ETH": 1}
    assert result.report["lost_answers"] == 1 and result.report["cut_answers"] == 0
    assert read(folder / "calls" / "02-planner-round-1" / "error.json")["type"] == "ModelServerError"


def test_one_more_try_is_all_there_is_whatever_went_wrong(tmp_path):
    script = Script(travel_agent=[EILAT], planner=[CUT, ModelServerError("scripted", "empty answer")])
    with pytest.raises(ModelServerError):
        run(tmp_path, script)
    saved = read(tmp_path / "run" / "result.json")
    assert (saved["status"], saved["cut_answers"], saved["lost_answers"]) == ("failed", 1, 1)


def test_a_used_up_plan_is_not_asked_again(tmp_path):
    script = Script(travel_agent=[EILAT], planner=[ModelRateLimitError("scripted", "limit"), proposal(S["s3"], WORLD, "ETH")])
    with pytest.raises(ModelRateLimitError):
        run(tmp_path, script)
    assert len(script.prompts("planner")) == 1


# --- vetoes ----------------------------------------------------------------------------------------------------------


def test_a_broken_rule_goes_back_to_the_planner_without_asking_the_auditors_model(tmp_path):
    broken = proposal(S["s3"], WORLD, "ETH", visits=CLOSED)
    script = Script(travel_agent=[EILAT, REPLAN], planner=[broken, proposal(S["s3"], WORLD, "ETH")], auditor=[approve])
    result, _, _ = run(tmp_path, script)
    assert result.status == "feasible" and len(script.seen["auditor"]) == 1
    assert steps(result)[5:] == [
        ("auditor", "veto", 1),
        ("travel_agent", "revise", 2),
        ("planner", "revise", 2),
        ("travel_agent", "revise", 2),
        ("auditor", "approve", 2),
        ("travel_agent", "approve", 2),
    ]
    second = script.prompts("planner")[1]
    assert "A-ETH-01" in second and REPLAN["request"] in second and "סבב 1" in second


def test_a_broken_plan_can_not_be_fixed_with_words(tmp_path):
    broken = proposal(S["s3"], WORLD, "ETH", visits=CLOSED)
    script = Script(
        travel_agent=[EILAT, REWORD, REPLAN], planner=[broken, proposal(S["s3"], WORLD, "ETH")], auditor=[approve]
    )
    result, _, _ = run(tmp_path, script)
    assert result.status == "feasible" and not script.unused


def test_a_false_reason_is_reworded_and_the_plan_stays(tmp_path):
    first = proposal(S["s3"], WORLD, "ETH")
    first["narrative"]["tradeoffs"][0]["reason"] = "אין בעיר אף מלון שקט"
    fixed = proposal(S["s3"], WORLD, "ETH")["narrative"]
    script = Script(travel_agent=[EILAT, REWORD], planner=[first, fixed], auditor=[reject("אף מלון"), approve])
    result, team, _ = run(tmp_path, script)
    assert result.status == "feasible" and not script.unused
    assert result.plan["tradeoffs"][0]["reason"] == "החלטה שלי"
    routing, again = script.prompts("travel_agent")[1], script.prompts("planner")[1]
    assert "אף מלון" in routing and "זה לא מה שכתוב בעובדות" in routing
    assert "אף מלון" in again and "לא משתנה" in again
    assert "העתק מילה במילה" in again and "אל תחפש סיבה אחרת" in again
    assert result.report["vetoes"] == 1 and result.report["plan_changed_after_veto"] is False


def test_the_travel_agent_may_ask_for_a_new_plan_even_when_the_auditor_said_reword(tmp_path):
    first = proposal(S["s3"], WORLD, "ETH")
    first["narrative"]["tradeoffs"][0]["reason"] = "אין בעיר אף מלון שקט"
    second = proposal(S["s3"], WORLD, "ETH")
    second["draft"]["lodging"][0]["hotel_id"] = "H-ETH-1"
    script = Script(travel_agent=[EILAT, REPLAN], planner=[first, second], auditor=[reject("אף מלון"), approve])
    result, _, _ = run(tmp_path, script)
    assert result.plan["lodging"][0]["hotel_id"] == "H-ETH-1"
    assert result.report["plan_changed_after_veto"] is True


def test_three_rounds_without_agreement_are_not_called_impossible(tmp_path):
    broken = proposal(S["s3"], WORLD, "ETH", visits=CLOSED)
    script = Script(travel_agent=[EILAT, REPLAN, REPLAN], planner=[broken] * 3)
    result, _, folder = run(tmp_path, script)
    assert result.status == "unresolved" and result.plan is None
    assert steps(result)[-1] == ("travel_agent", "escalate", 3)
    assert max(r for _, _, r in steps(result)) == 3
    assert not (folder / "trip_plan.json").exists()
    assert read(folder / "result.json")["status"] == "unresolved" and (folder / "trace.json").exists()


def test_an_agent_that_never_gives_a_usable_answer_ends_the_run_and_leaves_its_evidence(tmp_path):
    script = Script(travel_agent=[EILAT | {"destination": "ATH"}] * 3)
    with pytest.raises(UnexpectedModelBehavior):
        run(tmp_path, script)
    folder = tmp_path / "run"
    assert read(folder / "result.json")["status"] == "failed"
    assert len((folder / "messages.jsonl").read_text("utf-8").splitlines()) == 2
    assert not (folder / "trip_plan.json").exists()


# --- what is kept --------------------------------------------------------------------------------------------------


def test_every_call_and_every_message_is_kept(tmp_path):
    first = proposal(S["s3"], WORLD, "ETH")
    first["narrative"]["tradeoffs"][0]["reason"] = "אין בעיר אף מלון שקט"
    fixed = proposal(S["s3"], WORLD, "ETH")["narrative"]
    script = Script(travel_agent=[EILAT, REWORD], planner=[first, fixed], auditor=[reject("אף מלון"), approve])
    result, _, folder = run(tmp_path, script)
    calls = sorted(p.name for p in (folder / "calls").iterdir())
    assert calls == [
        "01-travel_agent-destination",
        "02-planner-round-1",
        "03-auditor-round-1",
        "04-travel_agent-route-2",
        "05-planner-round-2",
        "06-auditor-round-2",
    ]
    assert all((folder / "calls" / c / "input.txt").exists() for c in calls)
    lines = [json.loads(x) for x in (folder / "messages.jsonl").read_text("utf-8").splitlines()]
    assert [x["summary"] for x in lines] == [e["summary"] for e in result.trace]
    assert all("travel_agent" in (x["sender"], x["to"]) for x in lines)
    assert result.report["usage"]["requests"] == 6 and set(result.report["usage_by_agent"]) == set(script.seen)


def test_a_wish_that_was_given_up_keeps_its_traveler(tmp_path):
    """The planner may leave traveler_id out while its own claim says whose wish it was."""
    script = Script(travel_agent=[EILAT], planner=[proposal(S["s3"], WORLD, "ETH")], auditor=[approve])
    result, _, _ = run(tmp_path, script)
    assert [t["traveler_id"] for t in result.plan["tradeoffs"]] == ["noa", "noa", "itai"]


# --- a trip that can't work ----------------------------------------------------------------------------------------


def offers(*options):
    return {
        "offers": [
            {"option": o, "fixed_cost_cap": cap, "brief": "פשוט", "reason": "כולם נוסעים"} for o, cap in options
        ]
    }


def option_ids(prompt):
    """What the travel agent was shown: `O1` and so on, with the destination and what it gives up."""
    return {(m[2], m[3]): m[1] for m in re.finditer(r"^\[(O\d+)\] (\S+), (.+?)\. ", prompt, re.M)}


def rank(*wanted):
    def answer(messages):
        ids = option_ids(prompt_of(messages))
        return offers(*[(ids[key], 30000 if key == BUDGET else 17000) for key in wanted])

    return answer


BUDGET, RENEW, HOME = ("לונדון", "בחריגה מהתקציב"), ("אתונה", "אחרי חידוש דרכון"), ("אילת", "בלי הדרישה לחו\"ל")
QUESTION = {"question": "על מה מוותרים: על התקציב בלונדון, על זמן לחידוש הדרכון של יעל באתונה, או על הדרישה לחו\"ל באילת?"}


def three(scenario=S["s4"]):
    return [proposal(scenario, WORLD, d) for d in ("LON", "ATH", "ETH")]


def test_an_impossible_trip_ends_with_checked_alternatives_and_one_question(tmp_path):
    script = Script(travel_agent=[rank(BUDGET, RENEW, HOME), QUESTION], planner=three(), auditor=[approve] * 4)
    result, _, folder = run(tmp_path, script, "s4")
    assert result.status == "infeasible" and not script.unused
    raw = analysis.load_scenario("s4")
    assert analysis.check(result.plan, raw)[0] == []
    assert analysis.official().check_trace(result.trace, raw, "infeasible") == ([], [])
    assert [a["relaxes"] for a in result.plan["alternatives"]] == [["budget"], ["passport"], ["abroad_only"]]
    assert result.plan["question_for_human"] == QUESTION["question"]
    assert steps(result)[-1][:2] == ("travel_agent", "escalate")
    violated = " ".join(result.plan["violated_constraints"])
    assert "21,305" in violated and "17,000" in violated and "2027-06-11" in violated and 'חו"ל' in violated
    names = {e["summary"].split(":")[0] for e in result.trace if e["agent"] == "planner"}
    assert names == {"לונדון, בחריגה מהתקציב", "אתונה, אחרי חידוש דרכון", 'אילת, בלי הדרישה לחו"ל'}


def test_the_question_has_to_be_short(tmp_path):
    long = {"question": "עוד פרט על המסלול. " * 40 + QUESTION["question"]}
    script = Script(travel_agent=[rank(BUDGET, RENEW, HOME), long, QUESTION], planner=three(), auditor=[approve] * 4)
    result, _, _ = run(tmp_path, script, "s4")
    assert result.plan["question_for_human"] == QUESTION["question"]


def test_passport_details_never_reach_the_planner(tmp_path):
    def leaks(messages):
        ranking = rank(RENEW, BUDGET, HOME)(messages)
        ranking["offers"][0]["brief"] = "הדרכון של יעל תקף עד 2027-05-20"
        return ranking

    script = Script(
        travel_agent=[leaks, rank(RENEW, BUDGET, HOME), QUESTION],
        planner=[proposal(S["s4"], WORLD, d) for d in ("ATH", "LON", "ETH")],
        auditor=[approve] * 4,
    )
    result, _, _ = run(tmp_path, script, "s4")
    assert result.status == "infeasible" and not script.unused
    assert not any("2027-05-20" in p for p in script.prompts("planner"))


def test_the_ways_out_are_named_by_code(tmp_path):
    script = Script(travel_agent=[rank(BUDGET, RENEW, HOME), QUESTION], planner=three(), auditor=[approve] * 4)
    run(tmp_path, script, "s4")
    assert "`option` הוא הקוד בסוגריים, למשל O1" in script.prompts("travel_agent")[0]


def test_every_alternative_says_exactly_what_it_gives_up(tmp_path):
    script = Script(travel_agent=[rank(BUDGET, RENEW, HOME), QUESTION], planner=three(), auditor=[approve] * 4)
    result, _, _ = run(tmp_path, script, "s4")
    london, athens, eilat = [a["tradeoffs"][0] for a in result.plan["alternatives"]]
    total = result.plan["alternatives"][0]["budget"]["total"]
    assert f"{total:,}" in london["decision"] and f"{total - 17000:,}" in london["decision"]
    assert "רן" in london["decision"] and "4,500" in london["decision"]  # nobody else checks the cap any more
    assert athens["traveler_id"] == "yael" and "2027-05-20" in athens["reason"] and "2027-06-11" in athens["reason"]
    assert "לפני היציאה" in athens["decision"]
    assert 'חו"ל' in eilat["reason"]


def test_an_alternative_that_fails_is_dropped_and_the_next_one_is_tried(tmp_path):
    late = [{"date": "2027-03-11", "activity_id": "A-LON-02", "start": "05:00", "traveler_ids": ["noa"]}]
    broken = proposal(S["s4"], WORLD, "LON", visits=late)
    script = Script(
        travel_agent=[rank(BUDGET, RENEW, HOME), REPLAN, REPLAN, QUESTION],
        planner=[broken] * 3 + three()[1:],
        auditor=[approve] * 3,
    )
    result, _, _ = run(tmp_path, script, "s4")
    assert result.status == "infeasible" and not script.unused
    assert [a["relaxes"] for a in result.plan["alternatives"]] == [["passport"], ["abroad_only"]]
    assert result.report["alternatives_dropped"] == ["לונדון, בחריגה מהתקציב"]
    rounds = [(e["round"]) for e in result.trace if e["agent"] == "planner"]
    assert rounds == [1, 2, 3, 1, 1]  # each alternative counts its own


def test_a_false_question_is_sent_back(tmp_path):
    wrong = {"question": "לונדון, אתונה או אילת, כשאילת היא היחידה שכולם יכולים להגיע אליה?"}
    script = Script(
        travel_agent=[rank(BUDGET, RENEW, HOME), wrong, QUESTION],
        planner=three(),
        auditor=[approve] * 3 + [reject("היחידה"), approve],
    )
    result, _, _ = run(tmp_path, script, "s4")
    assert result.plan["question_for_human"] == QUESTION["question"] and not script.unused
    assert "היחידה" in script.prompts("travel_agent")[-1]
    assert steps(result)[-5:] == [
        ("travel_agent", "propose", 1),
        ("auditor", "veto", 1),
        ("travel_agent", "revise", 2),
        ("auditor", "approve", 2),
        ("travel_agent", "escalate", 2),
    ]


@pytest.mark.parametrize(
    "bad",
    [
        "לונדון, אתונה או אילת? ומה התקציב?",  # two questions
        "לונדון ב-20,000 ש\"ח, אתונה או אילת?",  # a price that no alternative has
        "לונדון או אתונה?",  # one alternative is missing
        "לונדון עם H-LON-1, אתונה או אילת?",  # a code nobody outside the team knows
    ],
)
def test_a_question_code_can_reject_never_reaches_the_auditor(tmp_path, bad):
    script = Script(
        travel_agent=[rank(BUDGET, RENEW, HOME), {"question": bad}, QUESTION], planner=three(), auditor=[approve] * 4
    )
    result, _, _ = run(tmp_path, script, "s4")
    assert result.plan["question_for_human"] == QUESTION["question"] and not script.unused


def test_the_open_question_is_saved_with_a_fingerprint(tmp_path):
    script = Script(travel_agent=[rank(BUDGET, RENEW, HOME), QUESTION], planner=three(), auditor=[approve] * 4)
    result, _, folder = run(tmp_path, script, "s4")
    saved = (folder / "open_question.json").read_bytes()
    question = json.loads(saved)
    assert question["question"] == QUESTION["question"] and len(question["alternatives"]) == 3
    assert question["alternatives"][1]["name"] == "אתונה, אחרי חידוש דרכון"
    assert result.report["open_question_sha256"] == hashlib.sha256(saved).hexdigest()


def test_alternatives_follow_the_input_and_not_the_scenario(tmp_path):
    """With a valid passport nothing has to be relaxed, and the same code plans an ordinary trip."""
    raw = analysis.load_scenario("s4")
    raw["travelers"][4]["passport_expires"] = "2030-01-01"
    renewed = Scenario.model_validate(raw)
    script = Script(
        travel_agent=[EILAT | {"destination": "ATH", "fixed_cost_cap": 14000}],
        planner=[proposal(renewed, WORLD, "ATH")],
        auditor=[approve],
    )
    result, _, _ = run(tmp_path, script, scenario=renewed)
    assert result.status == "feasible" and result.plan["destination"] == "ATH"


def test_a_group_that_leaves_someone_behind_says_who(tmp_path):
    without = ("אתונה", "בלי יעל")
    four = ["noa", "dana", "itai", "ran"]
    script = Script(
        travel_agent=[rank(without, BUDGET, HOME), QUESTION],
        planner=[proposal(S["s4"], WORLD, "ATH", four), *three()[::2]],
        auditor=[approve] * 4,
    )
    result, _, _ = run(tmp_path, script, "s4")
    first = result.plan["alternatives"][0]
    assert first["relaxes"] == ["everyone_travels"] and first["traveler_ids"] == four
    assert first["tradeoffs"][0]["traveler_id"] == "yael" and "יעל" in first["tradeoffs"][0]["decision"]
