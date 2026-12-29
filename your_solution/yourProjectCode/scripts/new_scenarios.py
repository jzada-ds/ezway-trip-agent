"""Makes the six new scenarios of PROTOCOL_2.md. The right answer comes from the official validator's own compute().

Nothing here uses feasibility.py, because the system under test decides with it.
"""

from __future__ import annotations

import copy
import json
import random
from collections.abc import Collection, Iterator
from datetime import date, timedelta
from itertools import product
from pathlib import Path
from typing import Any

from trip_quest.analysis import official, world
from trip_quest.baseline import PACKAGE
from trip_quest.config import EVALUATION

SEED = "c11-2026-12-29"
OUT = EVALUATION / "new_scenarios"
EACH = 3
"""Three with an answer and three without."""


def splits(people: list[str]) -> Iterator[list[list[str]]]:
    """Every way to divide people into rooms of one or two."""
    if not people:
        yield []
        return
    first, rest = people[0], people[1:]
    for tail in splits(rest):
        yield [[first], *tail]
    for other in rest:
        for tail in splits([p for p in rest if p != other]):
            yield [[first, other], *tail]


def cheapest(raw: dict[str, Any], city: str, going: list[str], relaxed: Collection[str]) -> int | None:
    """The least a legal trip there can cost. None when no choice of tickets and rooms is legal.

    Days stay empty and tickets are the cheapest that run, because an activity or a dearer ticket only adds cost.
    So if this search finds nothing, no plan exists.
    """
    data, trip = world(), raw["trip"]
    days = {"outbound": trip["start_date"], "return": trip["end_date"]}
    tickets = []
    for direction, day in days.items():
        name = official().dow(date.fromisoformat(day))
        runs = [t for t in data.transport.values() if (t["city"], t["direction"]) == (city, direction) and name in t["days"]]
        if not runs:
            return None
        best = min(runs, key=lambda t: t["price_pp"])
        tickets.append({"transport_id": best["id"], "date": day, "traveler_ids": going})
    documents = [{"doc_id": d, "traveler_ids": going} for d in data.rules["destinations"][city]["documents"]]
    hotels = [h["id"] for h in data.hotels.values() if h["city"] == city]
    found = []
    for rooms in splits(going):
        for chosen in product(hotels, repeat=len(rooms)):
            lodging = [
                {
                    "hotel_id": hotel,
                    "check_in": trip["start_date"],
                    "check_out": trip["end_date"],
                    "rooms": [{"room_type": "double" if len(room) == 2 else "single", "traveler_ids": room}],
                }
                for hotel, room in zip(chosen, rooms, strict=True)
            ]
            plan = {
                "destination": city,
                "traveler_ids": going,
                "transport": tickets,
                "lodging": lodging,
                "days": [],
                "documents": documents,
                "budget": {"total": 0},
                "_relax": list(relaxed),
            }
            failures: list[str] = []
            total, _ = official().compute(data, raw, plan, failures)
            if all(f.startswith("budget: הסכום ב-budget.total") for f in failures):
                found.append(round(total))
    return min(found, default=None)


def answers(raw: dict[str, Any], relaxed: Collection[str] = (), absent: Collection[str] = ()) -> dict[str, int]:
    going = [t["id"] for t in raw["travelers"] if t["id"] not in absent]
    costs = {city: cheapest(raw, city, going, relaxed) for city in raw["destinations_allowed"]}
    return {city: cost for city, cost in costs.items() if cost is not None}


def ways_out(raw: dict[str, Any]) -> list[str]:
    """Which single constraints open an answer when given up."""
    found = [c for c in ("budget", "passport", "abroad_only") if answers(raw, [c])]
    if any(answers(raw, ["everyone_travels"], [t["id"]]) for t in raw["travelers"]):
        found.append("everyone_travels")
    return found


def draw(rng: random.Random, bases: list[dict[str, Any]], solvable: bool) -> dict[str, Any]:
    raw = copy.deepcopy(rng.choice(bases))
    while True:
        start = date(2027, 1, 10) + timedelta(days=rng.randrange(320))
        end = start + timedelta(days=rng.choice([3, 4, 5]))
        if 5 not in (start.weekday(), end.weekday()):  # nothing runs on Saturday
            break
    raw["trip"] |= {"start_date": str(start), "end_date": str(end), "note": f"{(end - start).days + 1} ימים."}
    raw["abroad_only"] = rng.random() < 0.4
    people = raw["travelers"]
    for person in people:
        person |= {"passport_expires": "2031-01-01", "max_steps": None, "dietary": None, "personal_budget_ils": None, "notes": ""}
    rng.choice(people)["passport_expires"] = str(end + timedelta(days=rng.randrange(-20, 150)))
    rng.choice(people)["max_steps"] = rng.choice([5, 10, 20])
    rng.choice(people)["dietary"] = "vegetarian"
    raw["group_budget_ils"] = 10**6
    floors = answers(raw)
    if not floors:
        return raw
    floor = rng.choice(sorted(floors.values()))
    if solvable:
        raw["group_budget_ils"] = round(floor + len(people) * rng.randrange(250, 700), -2)
    else:
        raw["group_budget_ils"] = round(floor * rng.uniform(0.85, 0.98), -2)
    rng.choice(people)["personal_budget_ils"] = round(raw["group_budget_ils"] / len(people) * rng.uniform(0.95, 1.3), -2)
    return raw


def build() -> dict[str, dict[str, Any]]:
    rng = random.Random(SEED)
    bases = [json.loads(p.read_text("utf-8")) for p in sorted((PACKAGE / "scenarios").glob("*.json"))]
    kept: dict[bool, list[dict[str, Any]]] = {True: [], False: []}
    truth = {}
    while min(map(len, kept.values())) < EACH:
        solvable = len(kept[True]) < EACH
        raw = draw(rng, bases, solvable)
        costs = answers(raw)
        if solvable and (not costs or len(costs) == len(raw["destinations_allowed"])):
            continue  # it has to have an answer, and at least one destination has to be a trap
        if not solvable and (costs or len(ways_out(raw)) < 2):
            continue  # it has to have none, and at least two ways out to offer
        kept[solvable].append(raw)
    order = kept[True] + kept[False]
    rng.shuffle(order)
    files = {}
    for n, raw in enumerate(order, 1):
        name = f"n{n}"
        raw |= {"scenario_id": name, "title": f"תרחיש חדש {n}", "story": ""}
        files[f"{name}.json"] = raw
        costs = answers(raw)
        truth[name] = {"possible": costs} if costs else {"possible": {}, "ways_out": ways_out(raw)}
    return files | {"answers.json": truth}


def as_bytes(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


if __name__ == "__main__":
    for name, value in build().items():
        Path(OUT / name).write_bytes(as_bytes(value))
    print("written, contents not shown")
