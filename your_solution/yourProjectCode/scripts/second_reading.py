"""The second reading of C1, PROTOCOL_3.md section 4: one sheet for Claude Code and one for the owner of the project.

    uv run python scripts/second_reading.py

Both hold every sentence that at least one judge suspected. The owner's page never says who wrote a sentence, which judge
suspected it, why, or how many there were in each architecture.
"""

from __future__ import annotations

import json
import random
import runpy
from collections.abc import Mapping, Sequence
from typing import Any

from trip_quest.config import EVALUATION, PROJECT
from trip_quest.measure import Text, arms_texts, build_sheet, shuffled

BATCH = "c1-arms"
AUTHOR = "claude-haiku-5-5"
JUDGES = ("claude-sonnet-5-6", "claude-haiku-5-5")
OUT = EVALUATION / "human_labels" / "c1"


def readings(texts: Mapping[str, Text]) -> list[dict[str, list[dict[str, Any]]]]:
    passes = []
    for judge in JUDGES:
        read = {}
        for label in texts:
            (path,) = (EVALUATION / "judgements" / BATCH / judge / label).glob("run-*/output.json")
            read[label] = json.loads(path.read_text("utf-8"))["verdicts"]
        passes.append(read)
    return passes


def human_items(texts: Mapping[str, Text], passes: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    items = []
    for x in build_sheet(texts, passes):
        material = texts[x["text"]].material
        near = [[s.place, s.text] for s in material.sentences if abs(s.n - x["n"]) <= 2]
        item = {"source": f"{x['text']}/{x['n']}", "kind": "sentence", "text": [[x["place"], x["sentence"]]]}
        items.append(item | {"near": near, "facts": material.facts})
    random.Random(BATCH).shuffle(items)
    return [{"id": n, **item} for n, item in enumerate(items, 1)]


def human_page(items: list[dict[str, Any]]) -> str:
    page = runpy.run_path(str(PROJECT / "scripts" / "label_sheet.py"))["page"](items)
    return page.replace("trip-quest-labels-1", "trip-quest-labels-c1").replace('"answers.json"', '"answers-c1.json"')


if __name__ == "__main__":
    texts = shuffled(arms_texts(AUTHOR), seed=BATCH)
    passes = readings(texts)
    sheet = build_sheet(texts, passes)
    items = human_items(texts, passes)
    OUT.mkdir(parents=True)  # made once: a second sheet would change the numbers of the items
    files = {
        EVALUATION / "judgements" / BATCH / "sheet.json": json.dumps(sheet, ensure_ascii=False, indent=1) + "\n",
        OUT / "sources.json": json.dumps({str(i["id"]): i["source"] for i in items}, indent=2) + "\n",
        OUT / "sheet.html": human_page(items),
    }
    for path, content in files.items():
        path.write_bytes(content.encode("utf-8"))
    print(len(items), "items")
