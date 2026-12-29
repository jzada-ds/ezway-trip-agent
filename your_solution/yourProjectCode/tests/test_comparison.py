"""The comparison of the team with the single agent: its counts follow from the saved files."""

import json

import pytest

from trip_quest.config import EVALUATION
from trip_quest.measure import build_sheet, comparison_texts, read_rulings, shuffled, summary

BATCH = "m5-comparison"
FOLDER = EVALUATION / "judgements" / BATCH


def read(path):
    return json.loads(path.read_text("utf-8"))


@pytest.fixture(scope="module")
def counted():
    texts = shuffled(comparison_texts("claude-haiku-5-5"), seed=BATCH)
    passes = []
    for judge in ("claude-sonnet-5-6", "claude-haiku-5-5"):
        readings = {t: list((FOLDER / judge / t).glob("run-*/output.json")) for t in texts}
        assert all(len(r) == 1 for r in readings.values())
        passes.append({t: read(r[0])["verdicts"] for t, r in readings.items()})
    sheet = build_sheet(texts, passes)
    assert sheet == read(FOLDER / "sheet.json")
    return summary(texts, passes, read_rulings(FOLDER / "rulings.json", sheet))


def test_the_saved_summary_is_what_the_judgements_and_rulings_give(counted):
    assert counted == read(FOLDER / "summary.json")


def test_the_results_document_shows_the_same_counts(counted):
    text = (EVALUATION / "TEAM_RESULTS.md").read_text("utf-8")
    planned = [r for r in counted if not r["run"].endswith("run-04")]
    assert len(planned) == 16
    total = {
        side: tuple(sum(r[k] for r in planned if r["run"].startswith(side)) for k in ("reasons_false", "reasons_checked"))
        for side in ("single-agent", "team")
    }
    row = "| **סך הכול** | " + " | ".join("**{} מתוך {}**".format(*total[s]) for s in ("single-agent", "team")) + " |"
    assert row in text


def test_every_ruling_says_why(counted):
    assert all(r["why"].strip() for r in read(FOLDER / "rulings.json"))
