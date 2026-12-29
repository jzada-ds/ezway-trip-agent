"""The sheet the owner reads for C1: the same suspected sentences, with no hint of who wrote them or who suspected them."""

import json
import runpy
from types import SimpleNamespace

from trip_quest.config import PROJECT
from trip_quest.judge import Material, Sentence

SCRIPT = runpy.run_path(str(PROJECT / "scripts" / "second_reading.py"))
FACTS = {"ran": "רן. תקרה אישית: 3,200", "A-1": "מוזיאון"}


def text(name):
    sentences = [Sentence(n, f"תוכנית P1, פשרה {n}, הסיבה", f"{name} משפט {n}") for n in range(1, 6)]
    return SimpleNamespace(name=f"team/{name}", material=Material(FACTS, sentences))


def verdicts(*false):
    return [{"verdict": "false" if n in false else "true", "facts": ["ran"], "why": "סוד השופט"} for n in range(1, 6)]


TEXTS = {"text-01": text("א"), "text-02": text("ב")}
PASSES = [{"text-01": verdicts(2), "text-02": verdicts()}, {"text-01": verdicts(2, 4), "text-02": verdicts(5)}]


def test_every_sentence_that_any_judge_suspected_is_there_once():
    items = SCRIPT["human_items"](TEXTS, PASSES)
    assert sorted(i["source"] for i in items) == ["text-01/2", "text-01/4", "text-02/5"]
    assert sorted(i["id"] for i in items) == [1, 2, 3]


def test_the_reader_gets_every_fact_and_the_sentences_around():
    item = next(i for i in SCRIPT["human_items"](TEXTS, PASSES) if i["source"] == "text-01/2")
    assert item["facts"] == FACTS and [t for _, t in item["near"]] == [f"א משפט {n}" for n in range(1, 5)]


def test_nothing_on_the_page_says_who_wrote_it_or_what_a_judge_said():
    page = SCRIPT["human_page"](SCRIPT["human_items"](TEXTS, PASSES))
    assert "א משפט 2" in page and "תקרה אישית" in page
    for secret in ("text-01", "team/", "סוד השופט", '"source"', "trip-quest-labels-1", '"answers.json"'):
        assert secret not in page, secret
    assert json.dumps("answers-c1.json") in page
