"""Makes the blind labelling sheet of PROTOCOL_2.md: a page to open locally, with no hint of what anyone else decided."""

from __future__ import annotations

import json
import random
import re
from typing import Any

from trip_quest.baseline import SOLUTION
from trip_quest.cases import CASES, load_case
from trip_quest.config import EVALUATION
from trip_quest.measure import baseline_texts, shuffled
from trip_quest.stage3 import auditor_task

SEED = "c10-2026-12-29"
OUT = EVALUATION / "human_labels"
BATCH = "m3-baseline-2"
AUTHOR = "claude-haiku-5-5"
JUDGES = ("claude-sonnet-5-6", "claude-haiku-5-5")
PER_GROUP = 20
WINDOW = 5


def _words(text: str) -> list[str]:
    return re.sub(r"[^\w]+", " ", text).split()


def already_seen(sentence: str, shown: str) -> bool:
    """Whether a run of five words of this sentence, or all of a shorter one, was already shown to the reader."""
    words, page = _words(sentence), f" {' '.join(_words(shown))} "
    runs = [words[i : i + WINDOW] for i in range(max(1, len(words) - WINDOW + 1))]
    return any(f" {' '.join(run)} " in page for run in runs)


def tradeoff_items() -> list[dict[str, Any]]:
    items = []
    for path in sorted(CASES.glob("test-*.json")):
        case = load_case(path.stem)
        facts = auditor_task(case).facts
        for n, t in enumerate(case.narrative.tradeoffs, 1):
            text = [["הנושא", t.issue], ["ההחלטה", t.decision], ["הסיבה", t.reason]]
            items.append({"source": f"{path.stem}/{n}", "kind": "tradeoff", "text": text, "facts": facts})
    return items


def sentence_items() -> list[dict[str, Any]]:
    """Twenty sentences some judge suspected, and twenty that none did and at least one called true."""
    shown = (SOLUTION / "stage1-single-agent" / "failure-log.md").read_text("utf-8")
    groups: dict[bool, list[dict[str, Any]]] = {True: [], False: []}
    for label, text in shuffled(baseline_texts(AUTHOR), seed=BATCH).items():
        readings = []
        for judge in JUDGES:
            (path,) = (EVALUATION / "judgements" / BATCH / judge / label).glob("run-*/output.json")
            readings.append(json.loads(path.read_text("utf-8"))["verdicts"])
        sentences = text.material.sentences
        for i, s in enumerate(sentences):
            verdicts = {r[i]["verdict"] for r in readings}
            if already_seen(s.text, shown) or not verdicts & {"true", "false"}:
                continue
            near = [[x.place, x.text] for x in sentences[max(0, i - 2) : i + 3]]
            item = {"source": f"{label}/{s.n}", "kind": "sentence", "text": [[s.place, s.text]], "near": near}
            groups["false" in verdicts].append(item | {"facts": text.material.facts})
    rng = random.Random(SEED)
    return [item for group in (True, False) for item in rng.sample(groups[group], PER_GROUP)]


def build() -> list[dict[str, Any]]:
    items = tradeoff_items() + sentence_items()
    random.Random(SEED).shuffle(items)
    return [{"id": n, **item} for n, item in enumerate(items, 1)]


def page(items: list[dict[str, Any]]) -> str:
    """The reader sees a number and never the source."""
    visible = [{k: v for k, v in item.items() if k != "source"} for item in items]
    data = json.dumps(visible, ensure_ascii=False).replace("</", "<\\/")
    return (EVALUATION.parent / "scripts" / "label_sheet.html").read_text("utf-8").replace("/*ITEMS*/[]", data)


if __name__ == "__main__":
    items = build()
    OUT.mkdir(exist_ok=True)
    sources = {str(item["id"]): item["source"] for item in items}
    (OUT / "sources.json").write_bytes((json.dumps(sources, indent=2) + "\n").encode("utf-8"))
    (OUT / "sheet.html").write_bytes(page(items).encode("utf-8"))
    print(len(items), "items")
