"""The tables of C1, by PROTOCOL_3.md section 4. Reads saved files only, and calls no model.

    uv run python scripts/comparison_results.py            the tables
    uv run python scripts/comparison_results.py --write    puts them into evaluation/COMPARISON_RESULTS.md

Two rules that the protocol left open, set before the owner's reading existed:
- A sentence the owner could not check is never counted as false, and is shown apart. In a claim of a difference it counts
  against the side that looks better.
- A scenario where a run gave no answer has no claim about reasons, whichever way it would go. Its tokens still count.
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from trip_quest.analysis import check, read_plan
from trip_quest.baseline import PACKAGE, RUNS
from trip_quest.config import EVALUATION
from trip_quest.measure import arms_texts, read_rulings, shuffled
from trip_quest.metrics import wishes

MODEL = "claude-haiku-5-5"
BATCH = EVALUATION / "judgements" / "c1-arms"
LABELS = EVALUATION / "human_labels" / "c1"
RECORDED = EVALUATION / "comparison" / "scenarios"
DOCUMENT = EVALUATION / "COMPARISON_RESULTS.md"
ARMS = {"single": "סוכן יחיד", "solo": "סוכן יחיד עם כלים ובדיקות", "team": "צוות"}
SCENARIOS = {"s2": "feasible", "s3": "feasible", "s4": "infeasible"}
VERDICTS = {"false": True, "true": False, "not_checkable": None}
Row = dict[str, Any]


def _read(path: Path) -> Any:
    return json.loads(path.read_text("utf-8"))


def owner_labels(answers: Mapping[str, Any], sources: Mapping[str, str]) -> dict[tuple[str, int], bool | None]:
    """Whether the owner called each sentence false. None means they could not check it."""
    if answers.keys() != sources.keys() or any(a.get("verdict") not in VERDICTS for a in answers.values()):
        raise ValueError("every sentence on the sheet needs one label")
    where = {n: source.split("/") for n, source in sources.items()}
    return {(where[n][0], int(where[n][1])): VERDICTS[a["verdict"]] for n, a in answers.items()}


def runs() -> list[Row]:
    """One row for each counted run: what came out and what it cost. The readings are added by `read_reasons`."""
    texts = {t.name: t for t in arms_texts(MODEL)}
    rows = []
    for arm in ARMS:
        root = RUNS / MODEL if arm == "single" else RECORDED / arm / MODEL
        # The runs of stage 1 are one call each and all of them were answered, so they have no `result.json`.
        for path in sorted(root.glob("s*/run-*/" + ("output.txt" if arm == "single" else "result.json"))):
            scenario, run, folder = path.parts[-3], path.parts[-2], path.parent
            text = texts.get(f"{arm}/{scenario}/{run}")
            result = {"status": "answered", "usage": text.usage} if arm == "single" else _read(path)
            if scenario not in SCENARIOS or result["status"] == "interrupted":
                continue
            row = {"arm": arm, "scenario": scenario, "run": run, "answered": text is not None}
            row |= {key: int(result["usage"][key]) for key in ("output_tokens", "requests")}
            row |= {"rounds": result.get("rounds"), "vetoes": result.get("vetoes")}
            if text is not None:
                raw = _read(PACKAGE / "scenarios" / f"{scenario}.json")
                own = arm == "single"
                plan = read_plan((folder / "output.txt").read_bytes().decode("utf-8")) if own else _read(folder / "trip_plan.json")
                found = Counter(w["status"] for p in text.plans for w in wishes(p, text.scenario, text.world))
                row |= {"status": plan["status"], "right": plan["status"] == SCENARIOS[scenario]}
                row |= {"violations": len(check(plan, raw)[0]), "sentences": len(text.material.sentences)}
                row |= {"alternatives": len(plan.get("alternatives") or []), "wishes": found}
            rows.append(row)
    return rows


def both_readings() -> tuple[dict[tuple[str, int], bool], dict[tuple[str, int], bool | None]]:
    claude = read_rulings(BATCH / "rulings.json", _read(BATCH / "sheet.json"))
    owner = owner_labels(_read(LABELS / "answers-c1.json"), _read(LABELS / "sources.json"))
    if claude.keys() != owner.keys():
        raise ValueError("the two readers did not read the same sentences")
    return claude, owner


def _labels() -> dict[str, str]:
    """The run behind each mixed label."""
    return {label: t.name for label, t in shuffled(arms_texts(MODEL), seed="c1-arms").items()}


def read_reasons(rows: Sequence[Row]) -> list[Row]:
    """Adds how many sentences each of the two second readers called false."""
    name = {run: label for label, run in _labels().items()}
    claude, owner = both_readings()
    done = []
    for row in rows:
        label = name.get(f"{row['arm']}/{row['scenario']}/{row['run']}")
        mine, theirs = ([v for (text, _), v in read.items() if text == label] for read in (claude, owner))
        counts = {"claude": mine.count(True), "owner": theirs.count(True), "unknown": theirs.count(None)}
        done.append(row | (counts if row["answered"] else dict.fromkeys(counts)))
    return done


def better(ours: Sequence[Row], theirs: Sequence[Row], measure: str) -> bool:
    """Whether every run of one side is better than every run of the other. Lower is better in both measures."""
    if measure != "reasons":
        return max(r[measure] for r in ours) < min(r[measure] for r in theirs)
    if not all(r["answered"] for r in [*ours, *theirs]):
        return False
    by_claude = max(r["claude"] for r in ours) < min(r["claude"] for r in theirs)
    return by_claude and max(r["owner"] + r["unknown"] for r in ours) < min(r["owner"] for r in theirs)


def _of(rows: Sequence[Row], arm: str, scenario: str | None = None) -> list[Row]:
    return [r for r in rows if r["arm"] == arm and scenario in (None, r["scenario"])]


def _table(head: Sequence[str], lines: Sequence[Sequence[Any]]) -> str:
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    return "\n".join([*out, *("| " + " | ".join(map(str, line)) + " |" for line in lines)])


def outcomes(rows: Sequence[Row]) -> str:
    lines = []
    for arm, title in ARMS.items():
        own = _of(rows, arm)
        got = [r for r in own if r["answered"]]
        wish = sum((r["wishes"] for r in got), Counter())
        right = sum(r["right"] and not r["violations"] for r in got)
        tokens = f"{sum(r['output_tokens'] for r in own):,}"
        lines.append([title, f"{len(got)} מתוך {len(own)}", f"{right} מתוך {len(own)}", sum(r["violations"] for r in got)])
        lines[-1] += [f"{wish['met']} / {wish['explained']} / {wish['silent']}", sum(r["requests"] for r in own), tokens]
    head = ["", "קיבלנו תשובה", "סטטוס נכון ובלי הפרות", "הפרות", "רצונות: נענו / הוסברו / לא הוזכרו", "בקשות למודל"]
    return _table([*head, "טוקנים בפלט"], lines)


def reasons(rows: Sequence[Row]) -> str:
    def cell(own: Sequence[Row], reader: str) -> str:
        return " ; ".join("אין תשובה" if not r["answered"] else str(r[reader]) for r in own)

    lines = []
    for scenario in SCENARIOS:
        for arm, title in ARMS.items():
            own = _of(rows, arm, scenario)
            lines.append([scenario, title, cell(own, "claude"), cell(own, "owner"), cell(own, "unknown"), cell(own, "sentences")])
    for arm, title in ARMS.items():
        got = [r for r in _of(rows, arm) if r["answered"]]
        lines.append(["**הכול**", title, *(f"**{sum(r[k] for r in got)}**" for k in ("claude", "owner", "unknown", "sentences"))])
    head = ["תרחיש", "ארכיטקטורה", "שגויים, ספירה סופית", "בקריאה העיוורת של בעל הפרויקט", "סימן שאי אפשר לבדוק", "משפטים שנבדקו"]
    return _table(head, lines)


def differences(rows: Sequence[Row]) -> str:
    lines = []
    for ours, theirs in (("single", "solo"), ("solo", "team"), ("single", "team")):
        for scenario in SCENARIOS:
            a, b = _of(rows, ours, scenario), _of(rows, theirs, scenario)
            cells = []
            for measure in ("reasons", "output_tokens"):
                winner = ARMS[ours] if better(a, b, measure) else ARMS[theirs] if better(b, a, measure) else None
                missing = measure == "reasons" and not all(r["answered"] for r in [*a, *b])
                cells.append(f"טוב יותר: {winner}" if winner else "חסרה תשובה, אין טענה" if missing else "לא נמצא הבדל")
            lines.append([f"{ARMS[ours]} מול {ARMS[theirs]}", scenario, *cells])
    return _table(["השוואה", "תרחיש", "נימוקים", "טוקנים בפלט"], lines)


def every_run(rows: Sequence[Row]) -> str:
    lines = []
    for r in rows:
        rounds = r["rounds"]
        shown = "-" if not rounds else " / ".join(map(str, rounds.values())) if isinstance(rounds, dict) else rounds
        what = "**בלי תשובה**" if not r["answered"] else "תוכנית" if r["status"] == "feasible" else f"אין פתרון, {r['alternatives']} חלופות"
        veto = "-" if r["vetoes"] is None else r["vetoes"]
        lines.append([f"`{r['arm']}/{r['scenario']}/{r['run']}`", what, shown, veto, r["requests"], f"{r['output_tokens']:,}"])
    return _table(["ריצה", "תוצאה", "סבבים (לכל חלופה)", "החזרות לתיקון", "בקשות", "טוקנים בפלט"], lines)


def agreement(_: Sequence[Row]) -> str:
    claude, owner = both_readings()
    count = Counter((owner[k], claude[k]) for k in claude)
    lines = [["שניהם: שגוי", count[True, True]], ["שניהם: נכון", count[False, False]]]
    lines += [["רק Claude Code: שגוי", count[False, True]], ["רק בעל הפרויקט: שגוי", count[True, False]]]
    lines += [["בעל הפרויקט: אי אפשר לבדוק", count[None, True] + count[None, False]]]
    return _table(["הקריאה", "משפטים"], [*lines, ["**הכול**", f"**{len(claude)}**"]])


def disagreements(_: Sequence[Row]) -> str:
    claude, owner = both_readings()
    said, name = {True: "שגוי", False: "נכון", None: "אי אפשר לבדוק"}, _labels()
    text = {(x["text"], x["n"]): x["sentence"] for x in _read(BATCH / "sheet.json")}
    why = {(x["text"], x["n"]): x["why"] for x in _read(BATCH / "rulings.json")}
    lines = []
    for key in sorted(text, key=lambda k: (list(ARMS).index(name[k[0]].split("/")[0]), name[k[0]], k[1])):
        if claude[key] != owner[key]:
            cells = [f"`{name[key[0]]}`", text[key], said[owner[key]], f"{said[claude[key]]}: {why[key]}"]
            lines.append([" ".join(c.split()).replace("|", "/") for c in cells])
    return _table(["ריצה", "המשפט", "בעל הפרויקט", "Claude Code"], lines)


def tables() -> dict[str, str]:
    rows = read_reasons(runs())
    return {f.__name__: f(rows) for f in (outcomes, reasons, differences, agreement, disagreements, every_run)}


def filled(document: str, made: Mapping[str, str]) -> str:
    """The document with each table put between its own two marks."""
    for name, table in made.items():
        pattern = re.compile(rf"(<!-- {name} -->\n).*?(<!-- /{name} -->)", re.S)
        document, count = pattern.subn(lambda m, t=table: f"{m[1]}\n{t}\n\n{m[2]}", document)
        if count != 1:
            raise ValueError(f"the document needs one place for {name}")
    return document


if __name__ == "__main__":
    made = tables()
    if "--write" in sys.argv:
        DOCUMENT.write_bytes(filled(DOCUMENT.read_text("utf-8"), made).encode("utf-8"))
    else:
        print("\n\n".join(made.values()))
