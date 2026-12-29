"""Builds plans for tests: one clean plan, and random ones with mistakes. Never used by the system itself."""

from __future__ import annotations

import random
from datetime import timedelta

from trip_quest.models import Draft, Scenario, TripPlan, clock
from trip_quest.rules import leave_by, ready_at
from trip_quest.world import World


def random_plan(rng: random.Random, scenario: Scenario, world: World, mistakes: float) -> dict:
    """An official-format plan that follows the rules, except that each choice goes wrong with chance `mistakes`."""

    def slip() -> bool:
        return rng.random() < mistakes

    everyone = [t.id for t in scenario.travelers]
    going = [t for t in everyone if not slip()] or everyone
    place = rng.choice(scenario.destinations_allowed)
    menu = world.menu(place)
    start, end = scenario.trip.start_date, scenario.trip.end_date

    def suits(person: str, item) -> bool:
        limit = scenario.by_id[person].max_steps
        meat = getattr(item, "category", "") == "food" and not item.vegetarian_ok
        return (limit is None or item.steps <= limit) and not (meat and scenario.by_id[person].dietary)

    transport, window = [], [0, 24 * 60]
    for side, (direction, day) in enumerate((("outbound", start), ("return", end))):
        options = [t for t in menu.transport if t.direction == direction]
        main = rng.choice(options)
        groups: dict[str, list[str]] = {}
        for traveler in going:
            if not slip():
                groups.setdefault(rng.choice(options).id if slip() else main.id, []).append(traveler)
        window[side] = ready_at(main, world) if side == 0 else leave_by(main, world)
        for ticket, people in groups.items():
            day_used = day + timedelta(days=1) if slip() else day
            ticket = "T-XXX-00" if slip() else ticket
            transport.append({"transport_id": ticket, "date": str(day_used), "traveler_ids": people})

    stays: dict[tuple, list] = {}
    waiting = rng.sample(going, len(going))
    while waiting:
        size = rng.choice([1, 2, 2])
        people, waiting = waiting[:size], waiting[size:]
        kind = "double" if len(people) == 2 else rng.choice(["single", "double"])
        options = [h for h in menu.hotels if slip() or all(suits(p, h) for p in people)]
        if not options:
            continue
        hotel = "H-XXX-0" if slip() else rng.choice(options).id
        key = (hotel, str(start), str(end - timedelta(days=1) if slip() else end))
        stays.setdefault(key, []).append({"room_type": "single" if slip() else kind, "traveler_ids": people})
    lodging = [{"hotel_id": h, "check_in": a, "check_out": b, "rooms": r} for (h, a, b), r in stays.items()]

    days = []
    for offset in range(scenario.nights + 1):
        day, items, now = start + timedelta(days=offset), [], 0
        latest = 24 * 60 - 1
        if offset == 0:
            now = window[0]
        if offset == scenario.nights:
            latest = window[1]
        for activity in rng.sample(menu.activities, rng.randrange(5)):
            if slip():
                activity = rng.choice(list(world.activities.values()))
            hours = activity.hours_on(day)
            if hours is None and not slip():
                continue
            opens, closes = hours or (600, 1200)
            begin = max(now, opens) if activity.fixed_start is None else activity.fixed_start
            begin += rng.choice([-60, 45, 180]) if slip() else 0
            finish = begin + activity.duration_min - (15 if slip() else 0)
            if (finish > min(closes, latest) or begin < now) and not slip():
                continue
            if not 0 <= begin < finish < 24 * 60:
                continue
            people = [p for p in going if rng.random() < 0.7 and (slip() or suits(p, activity))]
            if not people and not slip():
                continue
            items.append(
                {"activity_id": activity.id, "start": clock(begin), "end": clock(finish), "traveler_ids": people}
            )
            now = max(now, finish)
        days.append({"date": str(day + timedelta(days=9) if slip() else day), "items": items})

    documents = [
        {"doc_id": d, "traveler_ids": [t for t in going if not slip()]} for d in world.rules.destinations[place].documents
    ]
    return {
        "scenario_id": scenario.scenario_id,
        "status": "feasible",
        "destination": place,
        "traveler_ids": going,
        "transport": transport,
        "lodging": lodging,
        "days": days,
        "documents": documents,
        "budget": {"total": 0},
        "tradeoffs": [],
    }


def clean_draft(scenario: Scenario, **changes) -> Draft:
    """A small valid s3 draft in Eilat."""
    everyone = [t.id for t in scenario.travelers]
    base = {
        "destination": "ETH",
        "traveler_ids": everyone,
        "transport": [
            {"transport_id": "T-ETH-F1", "traveler_ids": everyone},
            {"transport_id": "T-ETH-R2", "traveler_ids": everyone},
        ],
        "lodging": [
            {
                "hotel_id": "H-ETH-1",
                "rooms": [
                    {"room_type": "double", "traveler_ids": ["noa", "dana"]},
                    {"room_type": "double", "traveler_ids": ["itai", "ran"]},
                    {"room_type": "single", "traveler_ids": ["yael"]},
                ],
            }
        ],
        "visits": [
            {"date": f"2027-03-{day}", "activity_id": "A-ETH-01", "start": "09:00", "traveler_ids": everyone}
            for day in (22, 23, 24)
        ],
    }
    return Draft.model_validate(base | changes)


def plan_with(plan: TripPlan, change) -> TripPlan:
    """A copy of an official-format plan after `change` edited its plain dictionary."""
    raw = plan.to_official()
    change(raw)
    return TripPlan.model_validate(raw)


def bare_draft(scenario: Scenario, world: World, destination: str, going: list[str] | None = None) -> Draft:
    """Tickets and beds only: the cheapest tickets that run, and one hotel that everybody can enter."""
    going = going or [t.id for t in scenario.travelers]
    menu, trip = world.menu(destination), scenario.trip
    tickets = []
    for direction, day in (("outbound", trip.start_date), ("return", trip.end_date)):
        runs = [t for t in menu.transport if t.direction == direction and day.weekday() in t.weekdays]
        tickets.append({"transport_id": min(runs, key=lambda t: t.price_pp).id, "traveler_ids": going})
    limits = [t.max_steps for t in scenario.travelers if t.id in going and t.max_steps is not None]
    fits = [h for h in menu.hotels if all(h.steps <= limit for limit in limits)]
    hotel = min(fits, key=lambda h: h.room_price_per_night["double"])
    rooms = [going[i : i + 2] for i in range(0, len(going), 2)]
    rooms = [{"room_type": "double" if len(r) == 2 else "single", "traveler_ids": r} for r in rooms]
    return Draft.model_validate(
        {
            "destination": destination,
            "traveler_ids": going,
            "transport": tickets,
            "lodging": [{"hotel_id": hotel.id, "rooms": rooms}],
            "visits": [],
        }
    )


def bare_narrative(scenario: Scenario, going: list[str] | None = None) -> dict:
    """True reasons for a plan that answers no wish."""
    wanted = [(t, w) for t in scenario.travelers if going is None or t.id in going for w in t.wishes]
    return {
        "tradeoffs": [
            {
                "issue": f"{t.name}: {w}",
                "decision": "לא נענה בתוכנית הזו",
                "reason": "החלטה שלי",
                "claims": [{"kind": "has_wish", "traveler_id": t.id, "wish": w}],
            }
            for t, w in wanted
        ],
        "wishes": [{"traveler_id": t.id, "wish": w, "met": False, "item_ids": []} for t, w in wanted],
    }
