import asyncio
import json

import pytest
from plans import clean_draft
from pydantic_ai import UnexpectedModelBehavior
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from trip_quest.baseline import PACKAGE
from trip_quest.planner import PlanTask, Proposal, choices_open, planner_agent, planner_input, propose_until_legal
from trip_quest.world import World, load_scenario

WORLD = World.load(PACKAGE / "data")
S2 = load_scenario(PACKAGE / "scenarios" / "s2.json")
S3 = load_scenario(PACKAGE / "scenarios" / "s3.json")
S4 = load_scenario(PACKAGE / "scenarios" / "s4.json")
TASK = PlanTask(S3, WORLD, "ETH")

NARRATIVE = {
    "tradeoffs": [
        {
            "traveler_id": "itai",
            "issue": "איתי ביקש חיי לילה",
            "decision": "אין ערב בילוי",
            "reason": "הקבוצה נשארת יחד",
            "claims": [{"kind": "has_wish", "traveler_id": "itai", "wish": "חיי לילה"}],
        }
    ],
    "wishes": [
        {"traveler_id": "noa", "wish": "שקט", "met": True, "item_ids": ["H-ETH-1"]},
        {"traveler_id": "noa", "wish": "טבע", "met": True, "item_ids": ["A-ETH-01"]},
        {"traveler_id": "itai", "wish": "חיי לילה", "met": False, "item_ids": []},
    ],
}


def proposal(**changes):
    return {"draft": clean_draft(S3, **changes).model_dump(mode="json"), "narrative": NARRATIVE}


def model_of(*answers):
    left, seen = list(answers), []

    def reply(messages, info):
        seen.append(messages)
        turn = left.pop(0)
        return turn if isinstance(turn, ModelResponse) else ModelResponse(parts=[TextPart(json.dumps(turn, ensure_ascii=False))])

    return FunctionModel(reply), seen


def test_the_planner_sees_only_its_own_field():
    text = planner_input(TASK)
    assert "A-ETH-01" in text and "H-ETH-3" in text and "T-ETH-F1" in text
    assert "ATH" not in text and "LON" not in text
    assert "דרכון" not in text and all(str(t.passport_expires) not in text for t in S3.travelers)
    assert "חיי לילה" in text and "עד 10" in text and "6,000" in text


def test_an_unknown_id_or_another_destination_is_sent_back():
    wrong = proposal()
    wrong["draft"]["visits"][0]["activity_id"] = "A-ETH-77"
    moved = proposal()
    moved["draft"]["destination"] = "LON"
    model, seen = model_of(wrong, moved, proposal())
    result = asyncio.run(planner_agent().run(planner_input(TASK), model=model, deps=TASK))
    assert len(seen) == 3 and isinstance(result.output, Proposal)
    assert "A-ETH-77" in str(seen[1][-1].parts) and "ETH" in str(seen[2][-1].parts)


def test_a_broken_rule_is_not_fixed_silently_it_is_a_round(tmp_path):
    late = proposal(visits=[{"date": "2027-03-25", "activity_id": "A-ETH-01", "start": "14:00", "traveler_ids": ["noa"]}])
    model, seen = model_of(late, proposal())
    rounds = asyncio.run(propose_until_legal(TASK, tmp_path, model=model, settings={"max_tokens": 9}, facts={}))
    assert [r.round for r in rounds] == [1, 2]
    assert rounds[0].violations and not rounds[1].violations
    second = seen[1][-1].parts[-1].content
    assert rounds[0].violations[0].message in second and "14:00" in second
    assert (tmp_path / "round-1" / "output.json").exists() and (tmp_path / "round-2" / "output.json").exists()


def test_there_are_at_most_three_rounds(tmp_path):
    late = proposal(visits=[{"date": "2027-03-25", "activity_id": "A-ETH-01", "start": "14:00", "traveler_ids": ["noa"]}])
    model, seen = model_of(*[late] * 5)
    rounds = asyncio.run(propose_until_legal(TASK, tmp_path, model=model, settings={"max_tokens": 9}, facts={}))
    assert len(rounds) == 3 and rounds[-1].violations and len(seen) == 3


def test_a_false_reason_is_a_round_too(tmp_path):
    lie = proposal()
    lie["narrative"] = json.loads(json.dumps(NARRATIVE))
    lie["narrative"]["tradeoffs"][0]["claims"].append({"kind": "over_group_budget", "item_ids": ["A-ETH-07"]})
    model, _ = model_of(lie, proposal())
    rounds = asyncio.run(propose_until_legal(TASK, tmp_path, model=model, settings={"max_tokens": 9}, facts={}))
    assert [v.code for v in rounds[0].violations] == ["false_claim"] and len(rounds) == 2


def without_a_claim():
    """Names a hotel that no claim backs. True or not, nobody can check it."""
    bare = proposal()
    bare["narrative"] = json.loads(json.dumps(NARRATIVE))
    bare["narrative"]["tradeoffs"][0]["decision"] = "כולם ישנים ב-H-ETH-1"
    return bare


def test_a_missing_claim_is_an_unfinished_answer_and_not_a_round(tmp_path):
    model, seen = model_of(without_a_claim(), proposal())
    rounds = asyncio.run(propose_until_legal(TASK, tmp_path, model=model, settings={"max_tokens": 9}, facts={}))
    assert len(rounds) == 1 and not rounds[0].violations
    assert "H-ETH-1" in str(seen[1][-1].parts) and "uses" in str(seen[1][-1].parts)
    assert json.loads((tmp_path / "round-1" / "usage.json").read_text("utf-8"))["schema_retries"] == 1


def test_a_claim_that_stays_missing_becomes_a_veto(tmp_path):
    model, seen = model_of(*[without_a_claim()] * 3, proposal())
    rounds = asyncio.run(propose_until_legal(TASK, tmp_path, model=model, settings={"max_tokens": 9}, facts={}))
    assert [v.code for v in rounds[0].violations] == ["unsupported_item"]
    assert len(rounds) == 2 and not rounds[1].violations and len(seen) == 4


def call(tool, **arguments):
    return ModelResponse(parts=[ToolCallPart(tool, arguments)])


def answer_to(*turns):
    model, seen = model_of(*turns, proposal())
    asyncio.run(planner_agent().run(planner_input(TASK), model=model, deps=PlanTask(S3, WORLD, "ETH")))
    return str(seen[-1][-1].parts[0].content)


def test_the_quote_gives_facts_and_no_advice():
    text = answer_to(call("quote_draft", draft=clean_draft(S3).model_dump(mode="json")))
    # 2,800 for flights, 9,600 for rooms and 675 for snorkeling.
    assert "13,075" in text and "30,000" in text and "אין הפרות" in text


def test_the_quote_names_what_is_broken():
    draft = clean_draft(S3, visits=[{"date": "2027-03-22", "activity_id": "A-ETH-03", "start": "10:00", "traveler_ids": ["dana"]}])
    assert "40" in answer_to(call("quote_draft", draft=draft.model_dump(mode="json")))


def test_what_if_needs_a_quoted_draft_and_then_compares():
    assert "quote_draft" in answer_to(call("what_if", item_ids=["A-ETH-02"], traveler_id="ran"))
    quoted = call("quote_draft", draft=clean_draft(S3).model_dump(mode="json"))
    text = answer_to(quoted, call("what_if", item_ids=["A-ETH-02"], traveler_id="ran"))
    assert "13,295" in text and "6,000" in text


def test_it_stops_when_the_answer_never_fits():
    wrong = proposal()
    wrong["draft"]["visits"][0]["activity_id"] = "A-ETH-77"
    with pytest.raises(UnexpectedModelBehavior):
        asyncio.run(planner_agent().run("x", model=model_of(*[wrong] * 4)[0], deps=TASK))


def test_how_much_was_left_to_decide_is_counted():
    found = choices_open(PlanTask(S2, WORLD, "ETH"))
    assert found["transport_pairs"] == 9
    assert found["hotels"] == {"noa": 3, "dana": 2, "itai": 3, "ran": 3, "yael": 3}
    assert found["activities_by_day"]["2027-03-13"] == 3
    four = tuple(t.id for t in S4.travelers if t.id != "yael")
    tight = choices_open(PlanTask(S4, WORLD, "LON", going=four, relaxes=("everyone_travels",)))
    assert tight["transport_pairs"] == 1
