"""Applies evaluation/PROTOCOL.md to saved answers: judging, the sheet for the second reading, and the summary."""

from __future__ import annotations

import json
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from trip_quest.analysis import read_plan
from trip_quest.baseline import PACKAGE, RUNS
from trip_quest.config import EVALUATION
from trip_quest.explanations import Sentence, free_text, number, tradeoff_texts
from trip_quest.facts import fact_sheet
from trip_quest.judge import Material, tally
from trip_quest.metrics import quality, usage_of_response, wishes
from trip_quest.models import Scenario, TripPlan
from trip_quest.stage3 import AGENT_RUNS, planner_task
from trip_quest.world import World, load_scenario

USAGE = ("requests", "input_tokens", "output_tokens", "thinking_tokens", "model_seconds")
TEAM_RUNS = EVALUATION / "team_runs"
Verdicts = Mapping[str, Sequence[Mapping[str, Any]]]


@dataclass(frozen=True)
class Text:
    name: str
    scenario: Scenario
    world: World
    plans: list[TripPlan]
    material: Material
    usage: dict[str, float]


def baseline_texts(model: str) -> list[Text]:
    world, found = World.load(PACKAGE / "data"), []
    for folder in sorted((RUNS / model).glob("*/run-*")):
        if not (folder / "output.txt").exists():
            continue
        answer = (folder / "output.txt").read_bytes().decode("utf-8")
        scenario = load_scenario(PACKAGE / "scenarios" / f"{folder.parent.name}.json")
        raw = read_plan(answer) or {}
        plans = [TripPlan.model_validate(p) for p in raw.get("alternatives") or [raw]]
        material = Material(fact_sheet(plans, scenario, world), free_text(answer))
        usage = usage_of_response(json.loads((folder / "response_raw.json").read_text("utf-8")))
        found.append(Text(f"{folder.parent.name}/{folder.name}", scenario, world, plans, material, usage))
    return found


def planner_texts(model: str, root: Path = AGENT_RUNS / "planner") -> list[Text]:
    """The planner's exam runs: the reasons of the last proposal, and what all the proposals together took."""
    found = []
    for path in sorted(root.glob("*/run-*/derived/plan.json")):
        folder = path.parent.parent
        test = folder.parent.name
        request = json.loads((folder / "round-1" / "request.json").read_text("utf-8"))
        if test.startswith("practice") or request["model"] != model:
            continue
        answer, task = path.read_text("utf-8"), planner_task(test)
        plan = TripPlan.model_validate(json.loads(answer))
        material = Material(fact_sheet([plan], task.scenario, task.world), free_text(f"```json\n{answer}\n```"))
        rounds = [json.loads(p.read_text("utf-8")) for p in sorted(folder.glob("round-*/usage.json"))]
        usage = {key: round(sum(r[key] for r in rounds), 1) for key in USAGE}
        found.append(Text(f"{test}/{folder.name}", task.scenario, task.world, [plan], material, usage))
    return found


def team_texts(model: str, root: Path = TEAM_RUNS) -> list[Text]:
    """What the team's agents wrote in each final answer. A run with no answer has nothing to read and isn't here."""
    world, found = World.load(PACKAGE / "data"), []
    for path in sorted((root / model).glob("*/run-*/trip_plan.json")):
        folder, raw = path.parent, json.loads(path.read_text("utf-8"))
        scenario = load_scenario(PACKAGE / "scenarios" / f"{folder.parent.name}.json")
        plans = [TripPlan.model_validate(p) for p in raw.get("alternatives") or [raw]]
        parts = [("שאלה לנועה", raw["question_for_human"])] if raw.get("question_for_human") else []
        for n, plan in enumerate(raw.get("alternatives") or [raw], 1):
            # The first tradeoff of an alternative says what is given up, and code writes it from a template.
            written = plan["tradeoffs"][1:] if raw.get("alternatives") else plan["tradeoffs"]
            parts += tradeoff_texts({"tradeoffs": written}, f"תוכנית P{n}")
        used = json.loads((folder / "result.json").read_text("utf-8"))["usage"]
        material = Material(fact_sheet(plans, scenario, world), number(parts))
        name = f"{folder.parent.name}/{folder.name}"
        found.append(Text(name, scenario, world, plans, material, {key: used[key] for key in USAGE}))
    return found


def _shared_part(text: Text) -> Text:
    """The tradeoffs and the question: the only free text that both architectures have."""
    kept = [s for s in text.material.sentences if "פשרה" in s.place or s.place == "שאלה לנועה"]
    renumbered = [Sentence(n, s.place, s.text) for n, s in enumerate(kept, 1)]
    return replace(text, material=Material(text.material.facts, renumbered))


def comparison_texts(model: str, root: Path = TEAM_RUNS) -> list[Text]:
    """Both architectures in one batch, so the judges read them mixed."""
    sides = {"single-agent": baseline_texts(model), "team": team_texts(model, root)}
    return [replace(_shared_part(t), name=f"{side}/{t.name}") for side, texts in sides.items() for t in texts]


def arms_texts(model: str, root: Path = EVALUATION / "comparison" / "scenarios") -> list[Text]:
    """All three architectures in one batch. The first one's runs are those of stage 1."""
    sides = {"single": baseline_texts(model), "solo": team_texts(model, root / "solo")}
    sides["team"] = team_texts(model, root / "team")
    return [replace(_shared_part(t), name=f"{side}/{t.name}") for side, texts in sides.items() for t in texts]


def shuffled(texts: Sequence[Text], seed: str) -> dict[str, Text]:
    mixed = random.Random(seed).sample(list(texts), len(texts))
    return {f"text-{n:02d}": text for n, text in enumerate(mixed, 1)}


def build_sheet(texts: Mapping[str, Text], passes: Sequence[Verdicts]) -> list[dict[str, Any]]:
    """Every suspected sentence, next to the facts the judges relied on. Nothing here names the run."""
    sheet = []
    for label, text in texts.items():
        for i, sentence in enumerate(text.material.sentences):
            suspects = [p[label][i] for p in passes if p[label][i]["verdict"] == "false"]
            if suspects:
                ids = dict.fromkeys(f for v in suspects for f in v["facts"])
                sheet.append(
                    {
                        "text": label,
                        "n": sentence.n,
                        "place": sentence.place,
                        "sentence": sentence.text,
                        "judges": [v["why"] for v in suspects],
                        "facts": {f: text.material.facts[f] for f in ids},
                    }
                )
    return sheet


def read_rulings(path: Path, sheet: Sequence[Mapping[str, Any]]) -> dict[tuple[str, int], bool]:
    rulings = {(r["text"], r["n"]): r["false"] for r in json.loads(path.read_text("utf-8"))}
    wanted = {(x["text"], x["n"]) for x in sheet}
    if rulings.keys() != wanted:
        raise ValueError(f"rulings and sheet differ: {sorted(wanted ^ rulings.keys())}")
    return rulings


def summary(
    texts: Mapping[str, Text], passes: Sequence[Verdicts], rulings: Mapping[tuple[str, int], bool]
) -> list[dict[str, Any]]:
    rows = []
    for label, text in texts.items():
        confirmed = {n for (where, n), false in rulings.items() if where == label and false}
        verdicts = [[v["verdict"] for v in p[label]] for p in passes]
        rows.append(
            {
                "run": text.name,
                **tally(text.material.sentences, verdicts, confirmed),
                "wishes": [wishes(p, text.scenario, text.world) for p in text.plans],
                "plans": [quality(p, text.scenario, text.world) for p in text.plans],
                **text.usage,
            }
        )
    return sorted(rows, key=lambda r: r["run"])
