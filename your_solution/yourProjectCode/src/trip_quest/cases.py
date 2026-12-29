"""Loads the auditor's test cases: a plan, the reasons given for it, and optional changes to the scenario and data."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from typing import Any

from trip_quest.baseline import PACKAGE
from trip_quest.config import EVALUATION
from trip_quest.models import Draft, Narrative, Relaxable, Scenario, Trip, TripPlan
from trip_quest.rules import assemble
from trip_quest.world import World, load_scenario

CASES = EVALUATION / "auditor_cases"


@dataclass(frozen=True)
class Case:
    name: str
    scenario: Scenario
    world: World
    plan: TripPlan
    narrative: Narrative
    relaxes: tuple[Relaxable, ...]


def change_scenario(scenario: Scenario, changes: dict[str, Any]) -> Scenario:
    update: dict[str, Any] = {k: v for k, v in changes.items() if k == "group_budget_ils"}
    if trip := changes.get("trip"):
        update["trip"] = Trip.model_validate(trip)
    caps = changes.get("personal_budget_ils", {})
    update["travelers"] = tuple(
        t.model_copy(update={"personal_budget_ils": caps[t.id]}) if t.id in caps else t for t in scenario.travelers
    )
    return scenario.model_copy(update=update)


def change_world(world: World, changes: dict[str, dict[str, Any]]) -> World:
    groups = {
        group: getattr(world, group) | {i: getattr(world, group)[i].model_copy(update=u) for i, u in items.items()}
        for group, items in changes.items()
    }
    return replace(world, **groups)


def load_case(name: str) -> Case:
    raw = json.loads((CASES / f"{name}.json").read_text("utf-8"))
    scenario = load_scenario(PACKAGE / "scenarios" / f"{raw['scenario']}.json")
    scenario = change_scenario(scenario, raw.get("changes", {}))
    world = change_world(World.load(PACKAGE / "data"), raw.get("world_changes", {}))
    narrative = Narrative.model_validate({"tradeoffs": raw["tradeoffs"], "wishes": raw["wishes"]})
    plan = assemble(Draft.model_validate(raw["draft"]), scenario, world)
    relaxes = tuple(raw.get("relaxes", ()))
    return Case(name, scenario, world, plan.model_copy(update={"relaxes": list(relaxes) or None}), narrative, relaxes)


def labels() -> dict[str, list[dict[str, Any]]]:
    """The answers. Used for scoring only, after the agent's own answer is saved."""
    return json.loads((CASES / "labels.json").read_text("utf-8"))
