"""Loads the official data package. Nothing outside it exists for the agents."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple

from trip_quest.models import Activity, Hotel, Rules, Scenario, Transport


def _read(path: Path) -> Any:
    return json.loads(path.read_text("utf-8"))


def scenario_from(raw: dict[str, Any]) -> Scenario:
    return Scenario.model_validate(raw)


def load_scenario(path: Path) -> Scenario:
    return scenario_from(_read(path))


class Menu(NamedTuple):
    transport: list[Transport]
    hotels: list[Hotel]
    activities: list[Activity]


@dataclass(frozen=True)
class World:
    transport: dict[str, Transport]
    hotels: dict[str, Hotel]
    activities: dict[str, Activity]
    rules: Rules

    @classmethod
    def load(cls, folder: Path) -> World:
        def items(name: str, model: type) -> dict[str, Any]:
            return {x["id"]: model.model_validate(x) for x in _read(folder / f"{name}.json")}

        return cls(
            transport=items("transport", Transport),
            hotels=items("hotels", Hotel),
            activities=items("activities", Activity),
            rules=Rules.model_validate(_read(folder / "rules.json")),
        )

    def menu(self, destination: str) -> Menu:
        """Everything that can be booked at one destination."""
        groups = (self.transport, self.hotels, self.activities)
        return Menu(*([x for x in group.values() if x.city == destination] for group in groups))
