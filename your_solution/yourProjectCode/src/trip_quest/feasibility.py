"""Shows when no plan can exist, and which single constraint is in the way.

Everything here is a lower bound: the cheapest tickets, beds, documents and local transport, with no activities at all.
A destination is ruled out only when even that breaks a constraint, so ruling out is a proof. Not being ruled out is
not a promise, and no plan is returned: finding one is the planner's work.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, field
from fractions import Fraction
from functools import cache
from itertools import combinations

from trip_quest.models import Hotel, Relaxable, Scenario, Traveler
from trip_quest.rules import RELAXED_BY, Violation, destination_violations, money
from trip_quest.world import World


@dataclass(frozen=True)
class Screening:
    destination: str
    violations: list[Violation]
    floor_total: int | None = None
    """The least the whole group can pay. None when someone has no ticket or no bed at any price."""
    floor_per_traveler: dict[str, Fraction] = field(default_factory=dict)

    @property
    def open(self) -> bool:
        return not self.violations


@dataclass(frozen=True)
class Relaxation:
    """Giving up this one constraint is not ruled out for these destinations."""

    relaxes: Relaxable
    destinations: tuple[Screening, ...]
    leaves_out: tuple[str, ...] = ()


def _can_stay(person: Traveler, hotel: Hotel) -> bool:
    return person.max_steps is None or hotel.steps <= person.max_steps


def _cheapest_beds(people: tuple[Traveler, ...], hotels: list[Hotel]) -> int | None:
    """The least one night costs, over every way to split the group into rooms."""

    def room(kind: str, *guests: Traveler) -> int | None:
        prices = [h.room_price_per_night[kind] for h in hotels if all(_can_stay(g, h) for g in guests)]
        return min(prices, default=None)

    @cache
    def best(waiting: tuple[int, ...]) -> int | None:
        if not waiting:
            return 0
        first, rest = waiting[0], waiting[1:]
        options = [(room("single", people[first]), rest), (room("double", people[first]), rest)]
        options += [
            (room("double", people[first], people[other]), tuple(x for x in rest if x != other)) for other in rest
        ]
        totals = [price + tail for price, left in options if price is not None and (tail := best(left)) is not None]
        return min(totals, default=None)

    return best(tuple(range(len(people))))


def _cheapest_bed_for(person: Traveler, others: list[Traveler], hotels: list[Hotel]) -> Fraction | None:
    prices = []
    for hotel in hotels:
        if _can_stay(person, hotel):
            double = Fraction(hotel.room_price_per_night["double"])
            shared = any(_can_stay(other, hotel) for other in others)
            prices += [Fraction(hotel.room_price_per_night["single"]), double / 2 if shared else double]
    return min(prices, default=None)


def _screen_one(destination: str, people: tuple[Traveler, ...], scenario: Scenario, world: World) -> Screening:
    found = destination_violations(destination, [p.id for p in people], scenario, world)
    place = world.rules.destinations.get(destination)
    if place is None:
        return Screening(destination, found)
    menu, trip = world.menu(destination), scenario.trip

    each = place.local_transport_pp_per_day * (scenario.nights + 1)
    each += sum(world.rules.documents[d].fee_pp_ils for d in place.documents)
    for direction, label, day in (("outbound", "הלוך", trip.start_date), ("return", "חזור", trip.end_date)):
        fares = [t.price_pp for t in menu.transport if t.direction == direction and day.weekday() in t.weekdays]
        if not fares:
            found.append(Violation("no_service", f"{place.name}: אין כרטיסי {label} ב-{day}", date=day))
            return Screening(destination, found)
        each += min(fares)

    per_person = {}
    for person in people:
        bed = _cheapest_bed_for(person, [p for p in people if p is not person], menu.hotels)
        if bed is None:
            message = f"{place.name}: אין מלון עם עד {person.max_steps} מדרגות עבור {person.name}"
            found.append(Violation("steps", message, (person.id,), limit=person.max_steps))
            continue
        per_person[person.id] = each + bed * scenario.nights
        cap = person.personal_budget_ils
        if cap is not None and per_person[person.id] > cap:
            message = (
                f"{place.name}: {person.name} ישלם לפחות {money(per_person[person.id])} בלי פעילויות, "
                f"והתקרה היא {money(cap)}"
            )
            found.append(
                Violation("personal_budget", message, (person.id,), actual=round(per_person[person.id]), limit=cap)
            )
    beds = _cheapest_beds(people, menu.hotels)
    if beds is None:
        return Screening(destination, found, None, per_person)
    total = each * len(people) + beds * scenario.nights
    if total > scenario.group_budget_ils:
        message = (
            f"{place.name}: טיסות, לינה, מסמכים ותחבורה מקומית עולים לפחות {money(total)} בלי פעילויות, "
            f"והתקציב הוא {money(scenario.group_budget_ils)}"
        )
        found.append(Violation("group_budget", message, actual=total, limit=scenario.group_budget_ils))
    return Screening(destination, found, total, per_person)


def screen(
    scenario: Scenario, world: World, *, leaves_out: Collection[str] = (), relaxes: Collection[Relaxable] = ()
) -> list[Screening]:
    people = tuple(t for t in scenario.travelers if t.id not in leaves_out)
    results = []
    for destination in scenario.destinations_allowed:
        full = _screen_one(destination, people, scenario, world)
        kept = [v for v in full.violations if RELAXED_BY.get(v.code) not in relaxes]
        results.append(Screening(destination, kept, full.floor_total, full.floor_per_traveler))
    return results


def relaxation_options(scenario: Scenario, world: World) -> list[Relaxation]:
    """Every single constraint whose release is not ruled out. Empty when nothing has to be released."""
    if any(s.open for s in screen(scenario, world)):
        return []
    options = []
    for constraint in ("budget", "passport", "abroad_only"):
        if opened := tuple(s for s in screen(scenario, world, relaxes=[constraint]) if s.open):
            options.append(Relaxation(constraint, opened))
    everyone = [t.id for t in scenario.travelers]
    for size in range(1, len(everyone)):
        smaller = []
        for absent in combinations(everyone, size):
            results = screen(scenario, world, leaves_out=absent, relaxes=["everyone_travels"])
            if opened := tuple(s for s in results if s.open):
                smaller.append(Relaxation("everyone_travels", opened, absent))
        if smaller:  # leaving out more people than needed is never a better offer
            return options + smaller
    return options
