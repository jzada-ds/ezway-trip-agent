import asyncio
import json

import pytest
from pydantic_ai import UnexpectedModelBehavior
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from trip_quest.auditor import AuditTask, auditor_agent, auditor_input, check_by_code, decide, statements
from trip_quest.cases import load_case
from trip_quest.models import Narrative, TripPlan

CASE = load_case("practice-2")
TASK = AuditTask.of(CASE.scenario, CASE.world, [CASE.plan], [CASE.narrative], relaxes=CASE.relaxes)


def finding(n, status="supported", facts=("trip",), text="", remedy="none"):
    return {"n": n, "fact_ids": list(facts), "finding": text, "status": status, "remedy": remedy}


def everything_fine(**changes):
    found = [finding(s.n) for s in TASK.sentences]
    for n, change in changes.items():
        found[int(n[1:]) - 1] = finding(int(n[1:]), **change)
    return {"findings": found, "concerns": []}


def ask(*answers):
    left, seen = list(answers), []

    def reply(messages, info):
        seen.append(messages)
        turn = left.pop(0)
        return turn if isinstance(turn, ModelResponse) else ModelResponse(parts=[TextPart(json.dumps(turn, ensure_ascii=False))])

    result = asyncio.run(auditor_agent().run(auditor_input(TASK), model=FunctionModel(reply), deps=TASK))
    return result.output, seen


def test_the_auditor_reads_the_words_and_not_the_claims_of_the_author():
    text = auditor_input(TASK)
    assert CASE.narrative.tradeoffs[0].reason in text
    assert "claims" not in text and "not_allowed" not in text and '"kind"' not in text


def test_wishes_marked_as_met_are_read_too():
    places = [s.place for s in statements([CASE.narrative], CASE.scenario)]
    assert sum(p.endswith("רצון") for p in places) == 3


def test_a_contradiction_with_evidence_is_a_veto():
    n = next(s.n for s in TASK.sentences if "מגבלת המדרגות" in s.text)
    review, _ = ask(everything_fine(**{f"s{n}": {"status": "contradicted", "facts": ["H-ETH-1", "dana"], "text": "אין שם מדרגות", "remedy": "reconsider"}}))
    verdict = decide(TASK, check_by_code(TASK), review)
    assert verdict.decision == "veto"
    (evidence,) = verdict.evidence
    assert (evidence.source, evidence.owner) == ("auditor", "planner")
    assert "0 מדרגות" in evidence.facts["H-ETH-1"] and TASK.sentences[n - 1].text in evidence.message


@pytest.mark.parametrize(
    "bad",
    [
        {"status": "contradicted", "facts": [], "text": "לא נכון", "remedy": "reword"},
        {"status": "contradicted", "facts": ["made-up"], "text": "לא נכון", "remedy": "reword"},
        {"status": "contradicted", "facts": ["trip"], "text": "", "remedy": "reword"},
        {"status": "contradicted", "facts": ["trip"], "text": "לא נכון", "remedy": "none"},
    ],
)
def test_there_is_no_veto_without_evidence(bad):
    review, seen = ask(everything_fine(s1=bad), everything_fine())
    assert len(seen) == 2
    assert decide(TASK, check_by_code(TASK), review).decision == "approve"


def test_a_doubt_without_a_fact_is_a_concern_and_not_a_veto():
    review, _ = ask(everything_fine(s1={"status": "unsupported", "facts": [], "text": "אין בנתונים", "remedy": "none"}))
    verdict = decide(TASK, check_by_code(TASK), review)
    assert verdict.decision == "approve" and any("אין בנתונים" in c.message for c in verdict.concerns)


def test_a_skipped_statement_is_sent_back_and_then_the_run_stops():
    short = {"findings": everything_fine()["findings"][:-1], "concerns": []}
    _, seen = ask(short, everything_fine())
    assert len(seen) == 2
    with pytest.raises(UnexpectedModelBehavior):
        ask(short, short, short, everything_fine())


def test_a_broken_rule_is_a_veto_even_if_the_model_approves():
    raw = CASE.plan.to_official()
    raw["lodging"][0]["rooms"][0]["traveler_ids"] = ["noa"]
    task = AuditTask.of(CASE.scenario, CASE.world, [TripPlan.model_validate(raw)], [CASE.narrative])
    verdict = decide(task, check_by_code(task), None)
    assert verdict.decision == "veto"
    assert all(e.source == "code" and e.owner == "planner" for e in verdict.evidence if "מיטה" in e.message)


def test_a_false_claim_of_the_author_is_a_veto_even_if_the_model_approves():
    raw = CASE.narrative.model_dump(mode="json")
    raw["tradeoffs"][0]["claims"] = [{"kind": "not_allowed", "traveler_id": "dana", "item_ids": ["H-ETH-1"]}]
    task = AuditTask.of(CASE.scenario, CASE.world, [CASE.plan], [Narrative.model_validate(raw)])
    review, _ = ask(everything_fine())
    assert decide(task, check_by_code(task), review).decision == "veto"


def test_without_a_reading_the_reasons_are_never_approved():
    with pytest.raises(ValueError):
        decide(TASK, check_by_code(TASK), None)


def test_the_cost_tool_answers_with_both_limits():
    call = ModelResponse(parts=[ToolCallPart("cost_with", {"plan": "P1", "item_ids": ["A-ETH-02"], "traveler_id": "ran"})])
    _, seen = ask(call, everything_fine())
    answer = str(seen[1][-1].parts[0].content)
    # Ran pays 2,435 and the jeep tour is 220; the group is at 14,340.
    assert "2,655" in answer and "3,200" in answer and "14,560" in answer and "17,500" in answer


def test_the_cost_tool_explains_a_mistake_instead_of_failing():
    call = ModelResponse(parts=[ToolCallPart("cost_with", {"plan": "P7", "item_ids": ["A-ETH-99"], "traveler_id": "bob"})])
    _, seen = ask(call, everything_fine())
    assert "P7" in str(seen[1][-1].parts[0].content)


def test_an_id_copied_with_its_brackets_still_counts_as_evidence():
    review, seen = ask(everything_fine(s1={"status": "contradicted", "facts": ["[trip]"], "text": "לא נכון", "remedy": "reword"}))
    verdict = decide(TASK, check_by_code(TASK), review)
    assert len(seen) == 1 and list(verdict.evidence[-1].facts) == ["trip"]


def test_a_quoted_fact_line_is_read_as_its_id():
    line = "[H-ETH-1] מלון שקט, 0 מדרגות"
    review, seen = ask(everything_fine(s1={"status": "contradicted", "facts": [line], "text": "לא נכון", "remedy": "reword"}))
    verdict = decide(TASK, check_by_code(TASK), review)
    # The text comes from the fact sheet and not from what the model copied.
    assert len(seen) == 1 and verdict.evidence[-1].facts == {"H-ETH-1": TASK.facts["H-ETH-1"]}


def test_the_correction_names_the_ids_that_do_not_exist():
    bad = {"status": "contradicted", "facts": ["trip", "made-up"], "text": "לא נכון", "remedy": "reword"}
    _, seen = ask(everything_fine(s1=bad), everything_fine())
    sent_back = str(seen[1][-1].parts[-1].content)
    assert "made-up" in sent_back and "משפט 1" in sent_back


def test_a_calculation_can_be_cited_as_evidence():
    task = AuditTask.of(CASE.scenario, CASE.world, [CASE.plan], [CASE.narrative], relaxes=CASE.relaxes)
    call = ModelResponse(parts=[ToolCallPart("cost_with", {"plan": "P1", "item_ids": ["A-ETH-02"], "traveler_id": "ran"})])
    cites = everything_fine(s1={"status": "contradicted", "facts": ["calc-1"], "text": "לא חורג", "remedy": "reconsider"})
    left = [call, ModelResponse(parts=[TextPart(json.dumps(cites, ensure_ascii=False))])]
    model = FunctionModel(lambda messages, info: left.pop(0))
    review = asyncio.run(auditor_agent().run(auditor_input(task), model=model, deps=task)).output
    verdict = decide(task, check_by_code(task), review)
    assert "2,655" in verdict.evidence[-1].facts["calc-1"]
    assert "calc-1" not in auditor_input(task.__class__.of(CASE.scenario, CASE.world, [CASE.plan], [CASE.narrative]))
