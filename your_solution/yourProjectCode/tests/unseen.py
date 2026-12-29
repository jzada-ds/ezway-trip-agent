"""Invented worlds for tests: other places, ids, names, prices, hours, dates, people and limits.

Everything is written as raw JSON first, so the official validator and the tests can read it without the project's code.
"""

from __future__ import annotations

import json
import random
from datetime import date, timedelta
from pathlib import Path

from trip_quest.analysis import official
from trip_quest.models import Scenario
from trip_quest.world import World

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
NAMES = ["אורי", "תמר", "גיל", "מיכל", "עומר", "שירה", "איתמר", "הדס"]
WISHES = ["שקט", "טבע", "חיי לילה", "מוזיאונים", "אוכל טוב", "לישון עד מאוחר", "ים"]
CATEGORIES = ["nature", "culture", "food", "nightlife", "relax", "adventure"]


def at(total: int) -> str:
    return f"{total // 60:02d}:{total % 60:02d}"


def invent(rng: random.Random) -> tuple[dict, dict[str, list | dict]]:
    """A raw scenario and the four raw data files, with nothing taken from the real package."""
    places = rng.sample(["KRF", "OSL", "TBS", "HFA", "PMO"], 3)
    rules = {"room_types": {"single": 1, "double": 2}, "destinations": {}, "documents": {}}
    rules["days"] = {day: day for day in DAYS}
    rules["timing"] = {"flight_checkin_buffer_min": rng.randrange(60, 241, 15), "bus_buffer_min": rng.randrange(0, 61, 10)}
    transport, hotels, activities = [], [], []
    for place in places:
        kind = rng.choice([None, "schengen", "valid_through_stay"])
        passport = {"type": kind} if kind else None
        if kind == "schengen":
            passport["min_validity_months_after_departure"] = rng.randrange(1, 7)
        documents = []
        if rng.random() < 0.5:
            documents = [f"DOC-{place}-V"]
            rules["documents"][documents[0]] = {"name": f"אשרה {place}", "fee_pp_ils": rng.randrange(20, 400)}
        rules["destinations"][place] = {
            "name": f"עיר {place}",
            "abroad": rng.random() < 0.7,
            "transfer_min": rng.randrange(10, 100, 5),
            "local_transport_pp_per_day": rng.randrange(0, 120),
            "passport": passport,
            "documents": documents,
        }
        for direction, letter in (("outbound", "Q"), ("return", "Z")):
            for n in range(1, rng.randrange(3, 5)):
                leaves = rng.randrange(360, 1200, 5)
                transport.append(
                    {
                        "id": f"T-{place}-{letter}{n}",
                        "city": place,
                        "direction": direction,
                        "mode": rng.choice(["flight", "bus"]),
                        "name": f"קו {letter}{n} {place}",
                        "depart": at(leaves),
                        "arrive": at(leaves + rng.randrange(40, 200, 5)),
                        "price_pp": rng.randrange(60, 2500),
                        "days": DAYS,
                    }
                )
        for n in range(1, 4):
            hotels.append(
                {
                    "id": f"H-{place}-{n + 4}",
                    "city": place,
                    "name": f"מלון {n} {place}",
                    "steps": rng.choice([0, 3, 9, 15, 40]),
                    "quiet": rng.random() < 0.5,
                    "room_price_per_night": {"single": rng.randrange(150, 900), "double": rng.randrange(250, 1500)},
                    "notes": "",
                }
            )
        for n in range(1, 9):
            opens, length = rng.randrange(420, 1200, 15), rng.randrange(45, 200, 15)
            closes = min(opens + length + rng.randrange(0, 400, 15), 1435)
            opens = min(opens, closes - length)
            activities.append(
                {
                    "id": f"A-{place}-{n + 40}",
                    "city": place,
                    "name": f"אטרקציה {n} {place}",
                    "category": rng.choice(CATEGORIES),
                    "price_pp": rng.randrange(0, 700),
                    "duration_min": length,
                    "days": rng.sample(DAYS, rng.randrange(3, 8)),
                    "open": at(opens),
                    "close": at(closes),
                    "hours_override": {rng.choice(DAYS): [at(opens), at(opens + length)]} if rng.random() < 0.3 else {},
                    "steps": rng.choice([0, 2, 7, 12, 30]),
                    "quiet": rng.random() < 0.5,
                    "vegetarian_ok": rng.random() < 0.5,
                    "notes": "",
                }
            )
    start = date(2028, 1, 1) + timedelta(days=rng.randrange(900))
    end = start + timedelta(days=rng.randrange(2, 7))
    travelers = [
        {
            "id": f"p{n}",
            "name": name,
            "passport_expires": str(end + timedelta(days=rng.randrange(-20, 260))),
            "max_steps": rng.choice([None, None, 5, 9, 12]),
            "dietary": rng.choice([None, None, "vegetarian"]),
            "personal_budget_ils": rng.choice([None, rng.randrange(1500, 7000)]),
            "wishes": rng.sample(WISHES, rng.randrange(3)),
            "notes": "",
        }
        for n, name in enumerate(rng.sample(NAMES, rng.randrange(2, 7)))
    ]
    scenario = {
        "scenario_id": "unseen",
        "title": "",
        "story": "",
        "trip": {"start_date": str(start), "end_date": str(end)},
        "group_budget_ils": rng.randrange(6000, 40000),
        "abroad_only": rng.random() < 0.3,
        "destinations_allowed": places,
        "travelers": travelers,
    }
    return scenario, {"rules": rules, "transport": transport, "hotels": hotels, "activities": activities}


def load(folder: Path, raw_scenario: dict, data: dict) -> tuple[Scenario, World, object]:
    """The same invented world for the project's code and for the official validator."""
    for name, content in data.items():
        (folder / f"{name}.json").write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")
    return Scenario.model_validate(raw_scenario), World.load(folder), official().World(str(folder))
