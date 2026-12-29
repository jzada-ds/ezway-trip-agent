"""The human labels: the person's own, all of them, and published as they came out."""

import hashlib
import json
import sys

from trip_quest.config import EVALUATION, PROJECT

sys.path.insert(0, str(PROJECT / "scripts"))
import label_results  # noqa: E402

FOLDER = EVALUATION / "human_labels"


def test_the_answers_are_the_ones_the_person_gave():
    data = (FOLDER / "answers.json").read_bytes().replace(b"\r\n", b"\n")
    assert hashlib.sha256(data).hexdigest() == "fec53984af2c6cc8476740f97656d203506fb61a876fab670168011bc0916187"
    answers = json.loads(data)
    assert sorted(map(int, answers)) == list(range(1, 65))


def test_the_published_document_is_what_the_answers_give():
    assert (EVALUATION / "HUMAN_RESULTS.md").read_text("utf-8") == label_results.document()


def test_the_rule_set_in_advance_applies():
    rows = [r for r in label_results.compare() if r["kind"] == "sentence"]
    count = label_results.agreement(rows, "final")
    assert len(rows) == 40
    assert count["only human says false"] + count["only reader says false"] >= label_results.LIMIT
