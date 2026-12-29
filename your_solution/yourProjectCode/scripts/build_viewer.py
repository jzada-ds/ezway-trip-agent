"""Builds viewer/index.html from recorded runs: one file, no server, no key, no network.

    uv run python scripts/build_viewer.py
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from trip_quest.baseline import PACKAGE
from trip_quest.config import EVALUATION, PROJECT
from trip_quest.decision import choose, describe
from trip_quest.models import TripPlan
from trip_quest.pages import Line, traveler_page
from trip_quest.rules import money
from trip_quest.world import World, load_scenario

FINAL = "claude-sonnet-5-6"
RUNS = [
    ("s2", "claude-haiku-5-5", "run-02", False),
    ("s1", FINAL, "run-01", True),
    ("s2", FINAL, "run-01", True),
    ("s3", FINAL, "run-01", True),
    ("s4", FINAL, "run-01", True),
]
"""The four published answers, and one measured run whose reasons were rejected twice."""
VIEWER = PROJECT / "viewer"
WORLD = World.load(PACKAGE / "data")


def _read(path: Path) -> Any:
    return json.loads(path.read_text("utf-8"))


def _messages(folder: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (folder / "messages.jsonl").read_text("utf-8").splitlines()]


def _evidence(body: dict[str, Any]) -> list[str]:
    return [e if isinstance(e, str) else e["message"] for e in body.get("evidence", [])]


def _plans(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every plan of the run with its rounds, and which reasons are new in each round."""
    plans: list[dict[str, Any]] = []
    for m in messages:
        if m["sender"] != "planner":
            continue
        proposal = m["body"]["proposal"]
        reasons = [" ".join((t["issue"], t["decision"], t["reason"])) for t in proposal["narrative"]["tradeoffs"]]
        if m["action"] == "propose":
            plans.append({"place": WORLD.rules.destinations[proposal["draft"]["destination"]].name, "rounds": []})
        before = plans[-1]["rounds"][-1] if plans[-1]["rounds"] else None
        changed = [n for n, text in enumerate(reasons) if before and text not in before["reasons"]]
        same = before is not None and before["draft"] == proposal["draft"]
        plans[-1]["rounds"].append({"reasons": reasons, "changed": changed, "same_plan": same, "draft": proposal["draft"]})
    for plan in plans:
        for r in plan["rounds"]:
            del r["draft"]
    return plans


def _run(scenario: str, model: str, run: str, final: bool) -> dict[str, Any]:
    source = f"team_runs/{model}/{scenario}/{run}"
    messages = _messages(EVALUATION / source)
    shown = [
        {k: m[k] for k in ("step", "sender", "to", "action", "round", "summary")}
        | {"evidence": _evidence(m["body"]), "concerns": [c["message"] for c in m["body"].get("concerns", [])]}
        for m in messages
    ]
    title = load_scenario(PACKAGE / "scenarios" / f"{scenario}.json").title.split(":")[-1].strip()
    return {
        "scenario": scenario,
        "title": title,
        "model": model,
        "final": final,
        "source": source,
        "status": _read(EVALUATION / source / "result.json")["status"],
        "messages": shown,
        "plans": _plans(messages),
    }


def _days(plan: TripPlan, names: dict[str, str]) -> list[dict[str, Any]]:
    days = []
    for day in plan.days:
        visits = [
            {
                "time": f"{v.start}-{v.end}",
                "name": WORLD.activities[v.activity_id].name,
                "who": "כולם" if set(v.traveler_ids) == set(plan.traveler_ids) else ", ".join(names[t] for t in v.traveler_ids),
            }
            for v in sorted(day.items, key=lambda v: v.start)
        ]
        days.append({"date": f"{day.date.day}.{day.date.month}", "visits": visits})
    return days


def _question() -> dict[str, Any]:
    question = _read(EVALUATION / "team_runs" / FINAL / "s4" / "run-01" / "open_question.json")
    raw = _read(PACKAGE / "scenarios" / "s4.json")
    names, alternatives = {t["id"]: t["name"] for t in raw["travelers"]}, []
    for a in question["alternatives"]:
        plan, after = TripPlan.model_validate(a["plan"]), choose(question, a["n"], raw, WORLD)
        reasons = [{"issue": t.issue, "decision": t.decision, "reason": t.reason} for t in plan.tradeoffs or []]
        alternatives.append(
            {
                "n": a["n"],
                "name": a["name"],
                "total": money(plan.budget.total),
                "hotels": [WORLD.hotels[s.hotel_id].name for s in plan.lodging],
                "days": _days(plan, names),
                "reasons": reasons,
                "after": {"status": after.status, "changes": describe(after.changes, raw), "conditions": after.conditions},
            }
        )
    return {"text": question["question"], "alternatives": alternatives}


def _line(line: Line) -> dict[str, Any]:
    return {"text": line.text, "sources": line.sources}


def _pages() -> list[dict[str, Any]]:
    found = []
    for scenario, model, run, final in RUNS:
        folder = EVALUATION / "team_runs" / model / scenario / run
        plan = _read(folder / "trip_plan.json")
        if not final or plan["status"] != "feasible":
            continue
        loaded, messages = load_scenario(PACKAGE / "scenarios" / f"{scenario}.json"), _messages(folder)
        for t in loaded.travelers:
            page = traveler_page(t.id, plan, loaded, WORLD, messages)
            found.append(
                {
                    "scenario": scenario,
                    "name": page.name,
                    "title": page.title,
                    "sections": [{"title": k, "lines": [_line(x) for x in v]} for k, v in page.sections.items() if v],
                    "costs": [_line(line) for line, _ in page.costs],
                    "total": money(page.total),
                    "omitted": page.omitted,
                }
            )
    return found


def build() -> str:
    data = {"runs": [_run(*r) for r in RUNS], "question": _question(), "pages": _pages()}
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    return (VIEWER / "template.html").read_text("utf-8").replace("__DATA__", text)


if __name__ == "__main__":
    (VIEWER / "index.html").write_text(build(), "utf-8", newline="\n")
    print(VIEWER / "index.html")
