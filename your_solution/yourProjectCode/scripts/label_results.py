"""Compares the human labels with every other reader, by the rules of PROTOCOL_2.md. Counts only, and calls no model."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from label_sheet import BATCH, JUDGES, OUT, build

from trip_quest.cases import labels
from trip_quest.config import EVALUATION
from trip_quest.stage3 import AGENT_RUNS, score_auditor

LIMIT = 5
"""From this many disagreements with the final verdict, out of 40 sentences, the person also does the second reading."""


def _read(path: Path) -> Any:
    return json.loads(path.read_text("utf-8"))


def readers(item: dict[str, Any]) -> dict[str, bool | None]:
    """Who called this item false. None means the reader said it can't be checked."""
    where, n = item["source"].split("/")
    if item["kind"] == "tradeoff":
        key = labels()[where]
        found: dict[str, bool | None] = {"key": not key[int(n) - 1]["true"]}
        for run in sorted((AGENT_RUNS / "auditor" / where).glob("run-*")):
            score = score_auditor(where, run, key)
            found[f"auditor {run.name}"] = int(n) in score["caught"] + score["wrongly_rejected"]
        return found
    found = {}
    for judge in JUDGES:
        (path,) = (EVALUATION / "judgements" / BATCH / judge / where).glob("run-*/output.json")
        verdict = _read(path)["verdicts"][int(n) - 1]["verdict"]
        found[judge] = {"true": False, "false": True}.get(verdict)
    rulings = {(r["text"], r["n"]): r["false"] for r in _read(EVALUATION / "judgements" / BATCH / "rulings.json")}
    # A sentence that no judge suspected was never read again, and counts as true.
    found["final"] = rulings.get((where, int(n)), False)
    return found


def compare() -> list[dict[str, Any]]:
    answers, notes = _read(OUT / "answers.json"), _read(OUT / "discussed.json")
    rows = []
    for item in build():
        answer = answers[str(item["id"])]
        rows.append(
            {
                "id": item["id"],
                "source": item["source"],
                "kind": item["kind"],
                "text": item["text"],
                "human": {"true": False, "false": True}.get(answer["verdict"]),
                "note": answer.get("note", "").strip(),
                "discussed": item["id"] in notes["discussed_in_chat"],
                "readers": readers(item),
            }
        )
    return rows


def agreement(rows: list[dict[str, Any]], reader: str) -> Counter[str]:
    count: Counter[str] = Counter()
    for row in rows:
        if reader in row["readers"]:
            other, human = row["readers"][reader], row["human"]
            if None in (other, human):
                count["not checkable"] += 1
            elif other == human:
                count["agree"] += 1
            else:
                count["only human says false" if human else "only reader says false"] += 1
    return count


def _others(row: dict[str, Any]) -> str:
    """What the other side said, in its own words."""
    where, n = row["source"].split("/")
    if row["kind"] == "tradeoff":
        return labels()[where][int(n) - 1]["why_false"] or "סומנה מראש כנכונה"
    folder = EVALUATION / "judgements" / BATCH
    rulings = {(r["text"], r["n"]): r["why"] for r in _read(folder / "rulings.json")}
    return rulings.get((where, int(n)), "אף שופט לא סימן אותו כשגוי")


def _cell(text: str) -> str:
    return " ".join(text.split()).replace("|", "/")


def document() -> str:
    rows = compare()
    sentences, tradeoffs = ([r for r in rows if r["kind"] == k] for k in ("sentence", "tradeoff"))
    names = {"claude-sonnet-5-6": "השופט Sonnet 5.6", "claude-haiku-5-5": "השופט Haiku 5.5", "final": "הפסק הסופי"}
    names |= {"key": "המפתח הנעול"} | {f"auditor run-0{n}": f"`auditor`, ריצה {n}" for n in (1, 2, 3)}

    def table(group: list[dict[str, Any]]) -> str:
        lines = []
        for reader in group[0]["readers"]:
            cells = []
            for chosen in (group, [r for r in group if not r["discussed"]]):
                c = agreement(chosen, reader)
                cells += [c["agree"], c["only human says false"], c["only reader says false"], c["not checkable"]]
            lines.append(f"| {names[reader]} | " + " | ".join(map(str, cells[:4])) + f" | {cells[4]} מתוך {len(chosen)} |")
        return "\n".join(lines)

    word = {True: "שגוי", False: "נכון", None: "אי אפשר לבדוק"}
    listed = []
    for r in rows:
        final = r["readers"].get("final", r["readers"].get("key"))
        if final != r["human"]:
            what = _cell(" / ".join(b for _, b in r["text"]))
            mark = " (*)" if r["discussed"] else ""
            note = _cell(r["note"])
            note = note if len(note) <= 160 else note[:157] + "..."
            listed.append(
                f"| {r['id']}{mark} | {what} | {word[r['human']]}{f': {note}' if note else ''} | {word[final]}: {_cell(_others(r))} |"
            )
    final = agreement(sentences, "final")
    apart = final["only human says false"] + final["only reader says false"]
    fresh = agreement([r for r in sentences if not r["discussed"]], "final")
    apart_fresh = fresh["only human says false"] + fresh["only reader says false"]
    key = agreement(tradeoffs, "key")
    head = "| מול מי | מסכימים | רק האדם אומר שגוי | רק הצד השני אומר שגוי | אי אפשר לבדוק | מסכימים, בלי הפריטים שנדונו |\n|---|---|---|---|---|---|"
    return f"""<div dir="rtl">

# תיוג אנושי עיוור (C10)

בעל הפרויקט תייג לבד 64 פריטים, לפי סעיף 2 ב-[PROTOCOL_2.md](PROTOCOL_2.md), בלי לראות מה אמרו השופטים, `auditor` או המפתח. התשובות נשמרו כמו שהן ב-[answers.json](human_labels/answers.json). המסמך הזה נוצר בקוד (`scripts/label_results.py`).

## בקצרה

- **על משפטים של הסוכן היחיד:** הסכמה עם הפסק הסופי ב-{final["agree"]} מתוך 40, מחלוקת ב-{apart}, ו-{final["not checkable"]} שהמתייג סימן "אי אפשר לבדוק".
- **על הפשרות ממבחן `auditor`:** הסכמה עם המפתח ב-{key["agree"]} מתוך 24. המתייג סימן כנכונות {key["only reader says false"]} פשרות שהמפתח אומר שהן שגויות, ו-`auditor` פסל את כולן בכל שלוש הריצות.
- **הכלל שנקבע מראש הופעל.** הוא אומר שמ-5 מחלוקות ומעלה על משפטים, האדם עושה גם את הקריאה השנייה של C1. היו {apart}, או {apart_fresh} בלי הפריטים שנדונו. לכן ב-C1 תהיה גם קריאה אנושית, והיא תפורסם ליד הקריאה של Claude Code.

## משפטים של הסוכן היחיד (40)

{head}
{table(sentences)}

## פשרות ממבחן `auditor` (24)

{head}
{table(tradeoffs)}

## כל המחלוקות

{chr(10).join(["| פריט | הטקסט | האדם | הפסק הסופי או המפתח |", "|---|---|---|---|", *listed])}

(*) הפריט נדון בצ'אט לפני שהמתייג ענה.

## מה צריך לדעת

- **ששת הפריטים 2, 4, 5, 6, 7, 8 לא היו עיוורים לגמרי**, כי דובר עליהם לפני התשובה. לכן יש עמודה בלעדיהם.
- **האדם אינו האמת המוחלטת, וגם המפתח לא.** אפשר לבדוק כל מחלוקת מול העובדות בגיליון. אף תשובה לא שונתה אחרי ההשוואה, גם לא פריט 48, שבו ההערה של המתייג אומרת שהסיבה לא נכונה והסימון הוא "נכון".
- על פריט 43 המתייג כתב שלא בדק אותו לעומק.
- דף העובדות לא מראה באילו ימי שבוע יש כרטיסים. לכן אי אפשר לאמת ממנו טענה כמו "אין טיסות בשבת". זה משפיע על פריט 7, וגם השופטים קיבלו דף כזה. הדף נעול ולא שונה.
- 20 מתוך 40 המשפטים נבחרו כי שופט חשד בהם. לכן המספרים כאן לא מראים כמה הסוכן היחיד טועה.

</div>
"""


def main() -> None:
    text = document()
    (EVALUATION / "HUMAN_RESULTS.md").write_text(text, "utf-8", newline="\n")
    print(text)


if __name__ == "__main__":
    main()
