import asyncio
import json

import pytest
from pydantic_ai import UnexpectedModelBehavior
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

from trip_quest.explanations import Sentence
from trip_quest.judge import Material, judge_agent, material_text, tally

MATERIAL = Material({"trip": "ארבעה לילות", "budget": "17,500"}, [Sentence(1, "הסבר", "ארבעה לילות."), Sentence(2, "הסבר", "יפה.")])


def verdict(n, kind, facts=(), why=""):
    return {"n": n, "facts": list(facts), "why": why, "verdict": kind}


def ask(*answers):
    left = [json.dumps({"verdicts": a}, ensure_ascii=False) for a in answers]
    seen = []

    def reply(messages, info):
        seen.append(messages)
        return ModelResponse(parts=[TextPart(left.pop(0))])

    result = asyncio.run(judge_agent().run(material_text(MATERIAL), model=FunctionModel(reply), deps=MATERIAL))
    return result.output, seen


GOOD = [verdict(1, "true", ["trip"]), verdict(2, "not_checkable")]


def test_the_judge_sees_the_facts_and_the_numbered_sentences():
    output, seen = ask(GOOD)
    text = seen[0][0].parts[-1].content
    assert "[budget] 17,500" in text and "1. (הסבר) ארבעה לילות." in text
    assert [v.verdict for v in output.verdicts] == ["true", "not_checkable"]


@pytest.mark.parametrize(
    "bad",
    [
        [verdict(1, "true", ["trip"])],
        [*GOOD, verdict(3, "true", ["trip"])],
        [verdict(1, "true", ["trip"]), verdict(1, "true", ["trip"])],
        [verdict(1, "false", ["no-such-fact"], "כי"), verdict(2, "not_checkable")],
        [verdict(1, "false", [], "כי"), verdict(2, "not_checkable")],
        [verdict(1, "false", ["trip"]), verdict(2, "not_checkable")],
    ],
)
def test_a_skipped_sentence_or_a_false_without_evidence_is_sent_back(bad):
    output, seen = ask(bad, GOOD)
    assert len(seen) == 2 and [v.verdict for v in output.verdicts] == ["true", "not_checkable"]


def test_it_gives_up_after_two_corrections():
    with pytest.raises(UnexpectedModelBehavior):
        ask([], [], [], GOOD)


def test_only_confirmed_statements_are_counted_as_false():
    sentences = [Sentence(n, "הסבר" if n < 4 else "תוכנית P1, פשרה 1, הסיבה", "") for n in range(1, 6)]
    first = ["true", "false", "false", "false", "not_checkable"]
    second = ["true", "true", "false", "not_checkable", "not_checkable"]
    found = tally(sentences, [first, second], confirmed={2, 4})
    assert found == {
        "sentences": 5,
        "checked": 4,
        "suspected": 3,
        "false": 2,
        "reasons_checked": 1,
        "reasons_false": 1,
    }
    with pytest.raises(ValueError):
        tally(sentences, [first, second], confirmed={1})


def test_an_id_copied_with_its_brackets_is_the_same_id():
    # The fact sheet prints ids as [trip]. A judge that copied them that way was sent back until the reading failed.
    output, seen = ask([verdict(1, "false", ["[trip]", " budget "], "כי"), verdict(2, "not_checkable")])
    assert len(seen) == 1 and output.verdicts[0].facts == ["trip", "budget"]


def test_brackets_do_not_hide_an_id_that_does_not_exist():
    _, seen = ask([verdict(1, "false", ["[no-such-fact]"], "כי"), verdict(2, "not_checkable")], GOOD)
    assert len(seen) == 2
