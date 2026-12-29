"""Costs and hard constraints. Pure functions: a plan goes in, facts come out. Nothing here proposes or repairs a plan."""

from __future__ import annotations

import calendar
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import date as Date
from datetime import timedelta
from fractions import Fraction
from typing import Literal

from trip_quest.models import (
    Budget,
    Draft,
    PlannedDay,
    PlannedDocument,
    PlannedItem,
    PlannedStay,
    PlannedTicket,
    Relaxable,
    Scenario,
    Transport,
    TripPlan,
    clock,
    minutes,
)
from trip_quest.world import World

Owner = Literal["travel_agent", "planner"]

_TRAVEL_AGENT_DECIDES = {
    "destination",
    "abroad_only",
    "everyone_travels",
    "passport",
    "false_claim",
    "unsupported_number",
    "unsupported_item",
    "preference_without_source",
    "wish_missing",
    "wish_unknown",
    "wish_not_shown",
    "wish_unexplained",
}
RELAXED_BY: dict[str, Relaxable] = {
    "abroad_only": "abroad_only",
    "passport": "passport",
    "everyone_travels": "everyone_travels",
    "group_budget": "budget",
    "personal_budget": "budget",
}
CATEGORIES = ("transport", "lodging", "activities", "documents", "local_transport")


@dataclass(frozen=True)
class Violation:
    code: str
    message: str
    """In Hebrew, with the numbers, so it can be shown as evidence as it is."""
    traveler_ids: tuple[str, ...] = ()
    item_ids: tuple[str, ...] = ()
    date: Date | None = None
    actual: int | str | None = None
    limit: int | str | None = None
    severity: Literal["hard", "quality"] = "hard"

    @property
    def owner(self) -> Owner:
        return "travel_agent" if self.code in _TRAVEL_AGENT_DECIDES else "planner"


@dataclass(frozen=True)
class Cost:
    by_category: dict[str, int]
    per_traveler: dict[str, Fraction]

    @property
    def total(self) -> int:
        return sum(self.by_category.values())


@dataclass(frozen=True)
class Report:
    cost: Cost
    violations: list[Violation]

    @property
    def hard(self) -> list[Violation]:
        return [v for v in self.violations if v.severity == "hard"]


class DraftError(ValueError):
    """The draft can't be turned into a plan, so there is nothing to check yet."""


def add_months(day: Date, months: int) -> Date:
    year, month = divmod(day.month - 1 + months, 12)
    year, month = day.year + year, month + 1
    return Date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def money(amount: float | Fraction) -> str:
    """Whole shekels, unless a share of a room price left a fraction."""
    exact = round(float(amount), 2)
    return f'{int(exact) if exact.is_integer() else exact:,} ש"ח'


def ready_at(ticket: Transport, world: World) -> int:
    """When the first activity may start: arrival plus the transfer to the hotel."""
    return minutes(ticket.arrive) + world.rules.destinations[ticket.city].transfer_min


def leave_by(ticket: Transport, world: World) -> int:
    """When the last activity must end: departure, less the check-in buffer, less the transfer."""
    timing = world.rules.timing
    buffer = timing.flight_checkin_buffer_min if ticket.mode == "flight" else timing.bus_buffer_min
    return minutes(ticket.depart) - buffer - world.rules.destinations[ticket.city].transfer_min


def price(plan: TripPlan, scenario: Scenario, world: World) -> Cost:
    by_category = dict.fromkeys(CATEGORIES, 0)
    going = [t for t in plan.traveler_ids if t in scenario.by_id]
    per_traveler = {t: Fraction(0) for t in going}

    def charge(category: str, people: Iterable[str], each: int) -> None:
        for person in people:
            if person in per_traveler:
                by_category[category] += each
                per_traveler[person] += each

    for ticket in plan.transport:
        if item := world.transport.get(ticket.transport_id):
            charge("transport", ticket.traveler_ids, item.price_pp)
    for stay in plan.lodging:
        if hotel := world.hotels.get(stay.hotel_id):
            nights = max((stay.check_out - stay.check_in).days, 0)
            for room in stay.rooms:
                room_price = hotel.room_price_per_night[room.room_type] * nights
                by_category["lodging"] += room_price
                for person in room.traveler_ids:
                    if person in per_traveler:
                        per_traveler[person] += Fraction(room_price, len(room.traveler_ids))
    for day in plan.days:
        for visit in day.items:
            if activity := world.activities.get(visit.activity_id):
                charge("activities", visit.traveler_ids, activity.price_pp)
    for document in plan.documents:
        if known := world.rules.documents.get(document.doc_id):
            charge("documents", dict.fromkeys(document.traveler_ids), known.fee_pp_ils)
    if place := world.rules.destinations.get(plan.destination):
        charge("local_transport", going, place.local_transport_pp_per_day * (scenario.nights + 1))
    return Cost(by_category, per_traveler)


def assemble(draft: Draft, scenario: Scenario, world: World) -> TripPlan:
    """Fill in what follows from the choices: dates, end times, documents and prices. Choices are never changed."""
    problems = [
        f"{kind} לא קיים בחבילה: {item}"
        for kind, items, known in (
            ("יעד", [draft.destination], world.rules.destinations),
            ("כרטיס", [t.transport_id for t in draft.transport], world.transport),
            ("מלון", [s.hotel_id for s in draft.lodging], world.hotels),
            ("פעילות", [v.activity_id for v in draft.visits], world.activities),
        )
        for item in items
        if item not in known
    ]
    problems += [
        f"{v.activity_id} שמתחילה ב-{v.start} נמשכת אחרי חצות"
        for v in draft.visits
        if v.activity_id in world.activities
        and minutes(v.start) + world.activities[v.activity_id].duration_min >= 24 * 60
    ]
    if problems:
        raise DraftError("; ".join(problems))

    start, end = scenario.trip.start_date, scenario.trip.end_date
    dates = {start + timedelta(days=n) for n in range(scenario.nights + 1)} | {v.date for v in draft.visits}
    days = []
    for day in sorted(dates):
        visits = sorted((v for v in draft.visits if v.date == day), key=lambda v: (v.start, v.activity_id))
        items = [
            PlannedItem(
                activity_id=v.activity_id,
                start=v.start,
                end=clock(minutes(v.start) + world.activities[v.activity_id].duration_min),
                traveler_ids=v.traveler_ids,
            )
            for v in visits
        ]
        days.append(PlannedDay(date=day, items=items))
    plan = TripPlan(
        scenario_id=scenario.scenario_id,
        status="feasible",
        destination=draft.destination,
        traveler_ids=draft.traveler_ids,
        transport=[
            PlannedTicket(
                transport_id=t.transport_id,
                date=start if world.transport[t.transport_id].direction == "outbound" else end,
                traveler_ids=t.traveler_ids,
            )
            for t in draft.transport
        ],
        lodging=[PlannedStay(hotel_id=s.hotel_id, check_in=start, check_out=end, rooms=s.rooms) for s in draft.lodging],
        days=days,
        documents=[
            PlannedDocument(doc_id=d, traveler_ids=draft.traveler_ids)
            for d in world.rules.destinations[draft.destination].documents
        ],
        budget=Budget(total=0),
    )
    cost = price(plan, scenario, world)
    return plan.model_copy(update={"budget": Budget(total=cost.total, by_category=dict(cost.by_category))})


def destination_violations(
    destination: str, traveler_ids: Collection[str], scenario: Scenario, world: World
) -> list[Violation]:
    """What rules a destination out before anything is booked, cost aside."""
    place = world.rules.destinations.get(destination)
    if place is None or destination not in scenario.destinations_allowed:
        return [Violation("destination", f"היעד {destination} לא מותר בתרחיש", item_ids=(destination,))]
    found = []
    if scenario.abroad_only and not place.abroad:
        found.append(Violation("abroad_only", f'{place.name} בארץ, והתרחיש דורש יעד בחו"ל', item_ids=(destination,)))
    if missing := [t for t in scenario.travelers if t.id not in traveler_ids]:
        names = ", ".join(t.name for t in missing)
        found.append(
            Violation("everyone_travels", f"לא כולם נוסעים. חסרים: {names}", traveler_ids=tuple(t.id for t in missing))
        )
    if place.passport:
        needed = scenario.trip.end_date
        if place.passport.type == "schengen":
            needed = add_months(needed, place.passport.min_validity_months_after_departure)
        for person in scenario.travelers:
            if person.id in traveler_ids and person.passport_expires < needed:
                found.append(
                    Violation(
                        "passport",
                        f"{place.name}: הדרכון של {person.name} תקף עד {person.passport_expires}, ונדרש תוקף עד {needed}",
                        traveler_ids=(person.id,),
                        item_ids=(destination,),
                        actual=str(person.passport_expires),
                        limit=str(needed),
                    )
                )
    return found


class _Checker:
    def __init__(self, plan: TripPlan, scenario: Scenario, world: World) -> None:
        self.plan, self.scenario, self.world = plan, scenario, world
        self.going = [t for t in plan.traveler_ids if t in scenario.by_id]
        self.found: list[Violation] = []

    def add(self, code: str, message: str, people: Iterable[str] = (), items: Iterable[str] = (), **facts) -> None:
        self.found.append(Violation(code, message, traveler_ids=tuple(people), item_ids=tuple(items), **facts))

    def name(self, traveler: str) -> str:
        return self.scenario.by_id[traveler].name

    def people(self, listed: list[str], item: str) -> list[str]:
        """The travelers of one ticket, room or activity who really are on this trip."""
        if strangers := [t for t in listed if t not in self.going]:
            self.add("unknown_traveler", f"{item}: לא נוסעים בתוכנית: {', '.join(strangers)}", strangers, [item])
        if twice := [t for t, n in Counter(listed).items() if n > 1]:
            self.add("duplicate_traveler", f"{item}: מופיעים פעמיים: {', '.join(twice)}", twice, [item])
        return [t for t in listed if t in self.going]

    def steps(self, person: str, steps: int, item: str, day: Date | None = None) -> None:
        limit = self.scenario.by_id[person].max_steps
        if limit is not None and steps > limit:
            message = f"{item}: {steps} מדרגות, והמקסימום של {self.name(person)} הוא {limit}"
            self.add("steps", message, [person], [item], date=day, actual=steps, limit=limit)

    def documents(self) -> None:
        held = defaultdict(set)
        for document in self.plan.documents:
            if document.doc_id not in self.world.rules.documents:
                self.add("unknown_document", f"מסמך לא קיים בחבילה: {document.doc_id}", items=[document.doc_id])
            held[document.doc_id] |= set(document.traveler_ids)
        for needed in self.world.rules.destinations[self.plan.destination].documents:
            if lacking := [t for t in self.going if t not in held[needed]]:
                names = ", ".join(map(self.name, lacking))
                self.add("document_missing", f"חסר {self.world.rules.documents[needed].name} ל: {names}", lacking, [needed])

    def transport(self) -> tuple[dict[str, int], dict[str, int]]:
        ready, leave = {}, {}
        count: Counter[tuple[str, str]] = Counter()
        trip = self.scenario.trip
        for ticket in self.plan.transport:
            item = self.world.transport.get(ticket.transport_id)
            if item is None:
                self.add("unknown_transport", f"כרטיס לא קיים בחבילה: {ticket.transport_id}", items=[ticket.transport_id])
                continue
            if item.city != self.plan.destination:
                self.add("foreign_transport", f"{item.id} שייך ליעד אחר", items=[item.id])
                continue
            if ticket.date.weekday() not in item.weekdays:
                self.add("no_service", f"{item.id} לא פועל ב-{ticket.date}", items=[item.id], date=ticket.date)
            wanted = trip.start_date if item.direction == "outbound" else trip.end_date
            if ticket.date != wanted:
                self.add("ticket_date", f"{item.id} צריך להיות ב-{wanted}", items=[item.id], date=ticket.date)
            for person in self.people(ticket.traveler_ids, item.id):
                count[person, item.direction] += 1
                if item.direction == "outbound":
                    ready[person] = ready_at(item, self.world)
                else:
                    leave[person] = leave_by(item, self.world)
        for person in self.going:
            for direction, label in (("outbound", "הלוך"), ("return", "חזור")):
                if (n := count[person, direction]) != 1:
                    message = f"ל{self.name(person)} יש {n} כרטיסי {label} במקום אחד"
                    self.add("ticket_count", message, [person], actual=n, limit=1)
        return ready, leave

    def lodging(self) -> None:
        trip = self.scenario.trip
        beds: Counter[tuple[str, Date]] = Counter()
        for stay in self.plan.lodging:
            hotel = self.world.hotels.get(stay.hotel_id)
            if hotel is None:
                self.add("unknown_hotel", f"מלון לא קיים בחבילה: {stay.hotel_id}", items=[stay.hotel_id])
                continue
            if hotel.city != self.plan.destination:
                self.add("foreign_hotel", f"{hotel.id} נמצא ביעד אחר", items=[hotel.id])
                continue
            nights = (stay.check_out - stay.check_in).days
            if nights <= 0:
                self.add("stay_dates", f"{hotel.id}: היציאה חייבת להיות אחרי הכניסה", items=[hotel.id])
                continue
            if stay.check_in < trip.start_date or stay.check_out > trip.end_date:
                self.add("stay_outside_trip", f"{hotel.id}: הלינה חורגת מתאריכי הטיול", items=[hotel.id])
            for room in stay.rooms:
                capacity = self.world.rules.room_types[room.room_type]
                if not room.traveler_ids:
                    self.add("empty_room", f"{hotel.id}: חדר {room.room_type} ריק", items=[hotel.id])
                if (n := len(room.traveler_ids)) > capacity:
                    message = f"{hotel.id}: {n} אנשים בחדר {room.room_type}, והקיבולת היא {capacity}"
                    self.add("room_capacity", message, room.traveler_ids, [hotel.id], actual=n, limit=capacity)
                for person in self.people(room.traveler_ids, hotel.id):
                    self.steps(person, hotel.steps, hotel.id)
                    beds.update((person, stay.check_in + timedelta(days=k)) for k in range(nights))
        for person in self.going:
            for k in range(self.scenario.nights):
                night = trip.start_date + timedelta(days=k)
                if (n := beds[person, night]) != 1:
                    message = f"ל{self.name(person)} יש {n} מיטות בלילה של {night} במקום אחת"
                    self.add("bed_count", message, [person], date=night, actual=n, limit=1)

    def activities(self, ready: dict[str, int], leave: dict[str, int]) -> None:
        trip = self.scenario.trip
        busy: dict[tuple[str, Date], list[tuple[int, int, str]]] = defaultdict(list)
        for date, times in Counter(d.date for d in self.plan.days).items():
            if times > 1:
                self.add("duplicate_date", f"{date} מופיע {times} פעמים", date=date)
        for day in self.plan.days:
            if not trip.start_date <= day.date <= trip.end_date:
                self.add("outside_trip", f"{day.date} מחוץ לתאריכי הטיול", date=day.date)
            for visit in day.items:
                self.visit(day.date, visit, ready, leave, busy)
        for k in range(1, self.scenario.nights):
            day = trip.start_date + timedelta(days=k)
            if idle := [t for t in self.going if not busy[t, day]]:
                message = f"אין תוכנית ל-{day} עבור: {', '.join(map(self.name, idle))}"
                self.add("idle_day", message, idle, date=day, severity="quality")

    def visit(self, day: Date, visit: PlannedItem, ready: dict, leave: dict, busy: dict) -> None:
        item = self.world.activities.get(visit.activity_id)
        if item is None:
            self.add("unknown_activity", f"פעילות לא קיימת בחבילה: {visit.activity_id}", items=[visit.activity_id])
            return
        if item.city != self.plan.destination:
            self.add("foreign_activity", f"{item.id} נמצאת ביעד אחר", items=[item.id], date=day)
            return
        hours = item.hours_on(day)
        if hours is None:
            self.add("closed_day", f"{item.id} ({item.name}) סגורה ב-{day}", items=[item.id], date=day)
            return
        start, end = minutes(visit.start), minutes(visit.end)
        if start < hours[0] or end > hours[1]:
            message = f"{item.id} פתוחה {clock(hours[0])}-{clock(hours[1])} ב-{day}, והתוכנית היא {visit.start}-{visit.end}"
            self.add("closed_hours", message, items=[item.id], date=day)
        if end - start < item.duration_min:
            message = f"{item.id} נמשכת לפחות {item.duration_min} דקות"
            self.add("too_short", message, items=[item.id], date=day, actual=end - start, limit=item.duration_min)
        if item.fixed_start is not None and start != item.fixed_start:
            message = f"{item.id} יוצאת פעם אחת ביום, ב-{clock(item.fixed_start)}"
            self.add("fixed_start", message, items=[item.id], date=day, actual=visit.start, limit=clock(item.fixed_start))
        if not visit.traveler_ids:
            self.add("no_participants", f"{item.id} ב-{day} בלי משתתפים", items=[item.id], date=day)
        for person in self.people(visit.traveler_ids, item.id):
            name = self.name(person)
            self.steps(person, item.steps, item.id, day)
            if self.scenario.by_id[person].dietary == "vegetarian" and item.category == "food" and not item.vegetarian_ok:
                self.add("dietary", f"{item.id} ({item.name}) לא מתאימה לתזונה של {name}", [person], [item.id], date=day)
            if day == self.scenario.trip.start_date and start < ready.get(person, 0):
                message = f"{name} מגיע/ה למלון ב-{clock(ready[person])}, ו-{item.id} מתחילה ב-{visit.start}"
                self.add("before_arrival", message, [person], [item.id], date=day, actual=visit.start, limit=clock(ready[person]))
            if day == self.scenario.trip.end_date and end > leave.get(person, 24 * 60):
                message = f"{name} צריך/ה לצאת עד {clock(leave[person])}, ו-{item.id} נגמרת ב-{visit.end}"
                self.add("after_departure", message, [person], [item.id], date=day, actual=visit.end, limit=clock(leave[person]))
            for other_start, other_end, other in busy[person, day]:
                if start < other_end and other_start < end:
                    self.add("overlap", f"{name} ב-{other} וב-{item.id} באותו זמן, {day}", [person], [other, item.id], date=day)
            busy[person, day].append((start, end, item.id))

    def budget(self, cost: Cost) -> None:
        declared = self.plan.budget
        if abs(declared.total - cost.total) > 1:
            message = f"הסכום שהוצהר הוא {declared.total}, והחישוב הוא {cost.total}"
            self.add("budget_total", message, actual=str(declared.total), limit=cost.total)
        for category, amount in declared.by_category.items():
            if abs(amount - cost.by_category.get(category, 0)) > 1:
                message = f"הסכום שהוצהר ל-{category} הוא {amount}, והחישוב הוא {cost.by_category.get(category, 0)}"
                self.add("category_mismatch", message, actual=str(amount), limit=cost.by_category.get(category, 0))
        if cost.total > (cap := self.scenario.group_budget_ils):
            message = f"העלות {money(cost.total)} חורגת ב-{money(cost.total - cap)} מתקציב הקבוצה, {money(cap)}"
            self.add("group_budget", message, actual=cost.total, limit=cap)
        for person, amount in cost.per_traveler.items():
            cap = self.scenario.by_id[person].personal_budget_ils
            if cap is not None and amount > cap:
                message = f"העלות של {self.name(person)}, {money(amount)}, חורגת ב-{money(amount - cap)} מהתקרה, {money(cap)}"
                self.add("personal_budget", message, [person], actual=round(amount), limit=cap)


def check(plan: TripPlan, scenario: Scenario, world: World, *, relaxes: Collection[Relaxable] = ()) -> Report:
    """Every violation in the plan. `relaxes` names the constraints an alternative openly gives up."""
    cost = price(plan, scenario, world)
    checker = _Checker(plan, scenario, world)
    checker.found += destination_violations(plan.destination, plan.traveler_ids, scenario, world)
    if not any(v.code == "destination" for v in checker.found):
        checker.people(plan.traveler_ids, "traveler_ids") if set(plan.traveler_ids) - set(scenario.by_id) else None
        checker.documents()
        ready, leave = checker.transport()
        checker.lodging()
        checker.activities(ready, leave)
        checker.budget(cost)
    return Report(cost, [v for v in checker.found if RELAXED_BY.get(v.code) not in relaxes])
