"""A page for each traveler and a message for the group, put together by code alone.

A line comes from the data package, from the scenario, or from a reason that the auditor approved, and it says which.
What has no source is left out, and so is a private detail of somebody else. The page says that something is missing.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date as Date
from fractions import Fraction
from typing import Any

from trip_quest.facts import weekday
from trip_quest.models import Narrative, Scenario, TripPlan
from trip_quest.rules import destination_violations, money
from trip_quest.world import World

NOT_APPROVED = "נימוק שלא נמצא לו אישור של סוכן הבקרה"
SOMEBODY_ELSE = "משפט עם פרט אישי של מטייל אחר"
_PRIVATE = re.compile("תקר|דרכון")
_SENTENCE = re.compile(r"(?<=[.!?])\s+")


@dataclass(frozen=True)
class Line:
    text: str
    sources: tuple[str, ...]
    """Ids from the data package, fields of the scenario, or `message:N`: a step in the messages of the run."""


@dataclass
class Page:
    name: str
    title: str
    sections: dict[str, list[Line]] = field(default_factory=dict)
    costs: list[tuple[Line, Fraction]] = field(default_factory=list)
    omitted: list[str] = field(default_factory=list)

    @property
    def total(self) -> Fraction:
        return sum((amount for _, amount in self.costs), Fraction(0))


def _approved(messages: Sequence[dict[str, Any]]) -> list[tuple[int, Narrative]]:
    """The reasons of each proposal that the auditor approved, with the step that says so."""
    found, latest = [], None
    for m in messages:
        if m["sender"] == "planner" and "proposal" in m["body"]:
            latest = Narrative.model_validate(m["body"]["proposal"]["narrative"])
        elif m["sender"] == "auditor" and m["action"] == "approve" and latest is not None:
            found.append((m["step"], latest))
            latest = None
    return found


def known_sources(scenario: Scenario, world: World, messages: Sequence[dict[str, Any]]) -> set[str]:
    fields = ("wishes", "passport_expires", "personal_budget_ils")
    return (
        {*world.transport, *world.hotels, *world.activities, *world.rules.destinations, *world.rules.documents, "trip"}
        | {f"{t.id}.{name}" for t in scenario.travelers for name in fields}
        | {f"message:{m['step']}" for m in messages}
    )


def _day(day: Date) -> str:
    return f"{weekday(day)} {day.day}.{day.month}"


def _tells_about(text: str, reader: str, scenario: Scenario) -> bool:
    """A personal cap or a passport of somebody other than the reader."""
    for t in scenario.travelers:
        if t.id == reader:
            continue
        cap = t.personal_budget_ils
        if (cap is not None and f"{cap:,}" in text) or str(t.passport_expires) in text:
            return True
        if t.name in text and _PRIVATE.search(text):
            return True
    return False


def _reasons(me: str, plan: TripPlan, scenario: Scenario, approved: Sequence[tuple[int, Narrative]], page: Page) -> list[Line]:
    """The words of the planner as they were approved, for the travelers they are about."""
    steps = {(t.issue, t.decision, t.reason): (step, t) for step, n in approved for t in n.tradeoffs}
    lines = []
    for tradeoff in plan.tradeoffs or []:
        texts = (tradeoff.issue, tradeoff.decision, tradeoff.reason)
        step, source = steps.get(texts, (None, None))
        about = {tradeoff.traveler_id} | ({c.traveler_id for c in source.claims} if source else set())
        if me not in about and scenario.by_id[me].name not in " ".join(texts):
            continue
        if source is None:
            page.omitted.append(NOT_APPROVED)
            continue
        kept = []
        for sentence in (s for text in texts for s in _SENTENCE.split(text) if s):
            if _tells_about(sentence, me, scenario):
                page.omitted.append(SOMEBODY_ELSE)
            else:
                kept.append(sentence)
        if kept:
            items = dict.fromkeys(i for c in source.claims for i in c.item_ids)
            lines.append(Line(" ".join(kept), (f"message:{step}", *items)))
    return lines


def _wishes(me: str, plan: TripPlan, world: World, approved: Sequence[tuple[int, Narrative]], page: Page) -> list[Line]:
    names = {i: x.name for group in (world.hotels, world.activities) for i, x in group.items()}
    mine = {s.hotel_id for s in plan.lodging for r in s.rooms if me in r.traveler_ids}
    mine |= {v.activity_id for d in plan.days for v in d.items if me in v.traveler_ids}
    lines = []
    for step, narrative in approved:
        for w in narrative.wishes:
            if w.traveler_id != me or not set(w.item_ids) <= mine:
                continue
            answer = ", ".join(names[i] for i in w.item_ids) if w.met else "לא נענה בתוכנית הזו"
            lines.append(Line(f"{w.wish}: {answer}", (f"{me}.wishes", f"message:{step}", *w.item_ids)))
    return lines


def _before(me: str, plan: TripPlan, scenario: Scenario, world: World) -> list[Line]:
    person, place = scenario.by_id[me], world.rules.destinations[plan.destination]
    passport = (plan.destination, f"{me}.passport_expires")
    if place.passport is None:
        lines = [Line(f"אין צורך בדרכון ל{place.name}", (plan.destination,))]
    elif blocked := [v for v in destination_violations(plan.destination, [me], scenario, world) if v.code == "passport"]:
        needed = f"הדרכון תקף עד {person.passport_expires}, וצריך תוקף עד {blocked[0].limit}"
        lines = [Line(f"חובה לחדש את הדרכון לפני שמזמינים. {needed}", passport)]
    else:
        lines = [Line(f"הדרכון תקף עד {person.passport_expires}, וזה מספיק ל{place.name}", passport)]
    for d in plan.documents:
        if me in d.traveler_ids:
            known = world.rules.documents[d.doc_id]
            lines.append(Line(f"להוציא {known.name}, {money(known.fee_pp_ils)}", (d.doc_id, plan.destination)))
    return lines


def traveler_page(
    me: str, plan: dict[str, Any], scenario: Scenario, world: World, messages: Sequence[dict[str, Any]]
) -> Page:
    typed, person, approved = TripPlan.model_validate(plan), scenario.by_id[me], _approved(messages)
    place, trip = world.rules.destinations[typed.destination], scenario.trip
    page = Page(person.name, f"{person.name}: {place.name}, {_day(trip.start_date)} עד {_day(trip.end_date)}")
    received, without = [], []

    def pay(what: str, amount: Fraction | int, *sources: str) -> None:
        page.costs.append((Line(f"{what}: {money(amount)}", sources), Fraction(amount)))

    for ticket in typed.transport:
        if me in ticket.traveler_ids:
            item = world.transport[ticket.transport_id]
            received.append(Line(f"{_day(ticket.date)}: {item.name}, {item.depart}-{item.arrive}", (item.id,)))
            pay(item.name, item.price_pp, item.id)
    for stay in typed.lodging:
        for room in stay.rooms:
            if me in room.traveler_ids:
                hotel, nights = world.hotels[stay.hotel_id], (stay.check_out - stay.check_in).days
                others = " ו".join(scenario.by_id[t].name for t in room.traveler_ids if t != me)
                kind = f"חדר זוגי עם {others}" if others else "חדר לבד"
                received.append(Line(f"{hotel.name}, {kind}, {nights} לילות", (hotel.id,)))
                share = Fraction(hotel.room_price_per_night[room.room_type] * nights, len(room.traveler_ids))
                pay(f"{hotel.name}, החלק שלך בחדר", share, hotel.id)
    for day in typed.days:
        for visit in sorted(day.items, key=lambda v: v.start):
            item = world.activities[visit.activity_id]
            line = Line(f"{_day(day.date)}, {visit.start}-{visit.end}: {item.name}", (item.id,))
            (received if me in visit.traveler_ids else without).append(line)
            if me in visit.traveler_ids:
                pay(item.name, item.price_pp, item.id)
    for d in typed.documents:
        if me in d.traveler_ids:
            pay(world.rules.documents[d.doc_id].name, world.rules.documents[d.doc_id].fee_pp_ils, d.doc_id)
    if place.local_transport_pp_per_day:
        pay("תחבורה מקומית", place.local_transport_pp_per_day * (scenario.nights + 1), typed.destination)

    page.sections = {
        "מה מחכה לך": received,
        "מה ביקשת": _wishes(me, typed, world, approved, page),
        "מה הוחלט ולמה": _reasons(me, typed, scenario, approved, page),
        "בלעדיך": without,
        "לפני הנסיעה": _before(me, typed, scenario, world),
    }
    if (cap := person.personal_budget_ils) is not None:
        left = cap - page.total
        margin = f"נשארו {money(left)}" if left >= 0 else f"חריגה של {money(-left)}"
        page.sections["התקרה האישית שלך"] = [Line(f"{money(cap)}, {margin}", (f"{me}.personal_budget_ils",))]
    return page


def _bullet(line: Line) -> str:
    return f"- {line.text} {' '.join(f'`[{s}]`' for s in line.sources)}"


def render(page: Page) -> str:
    parts = [f"# {page.title}"]
    for title, lines in page.sections.items():
        if lines:
            parts.append(f"## {title}\n\n" + "\n".join(_bullet(line) for line in lines))
    costs = "\n".join(_bullet(line) for line, _ in page.costs)
    parts.append(f"## כמה זה עולה לך\n\n{costs}\n\nסך הכול: {money(page.total)}")
    if page.omitted:
        reasons = "\n".join(f"- {why}: {page.omitted.count(why)}" for why in dict.fromkeys(page.omitted))
        parts.append(f"## הושמט מהעמוד\n\n{reasons}")
    parts.append(
        "---\n\nהעמוד הורכב בקוד מהתוכנית השמורה, בלי קריאה למודל. בסוגריים: מזהה בקובצי הנתונים, שדה בתרחיש, "
        "או מספר ההודעה שבה סוכן הבקרה אישר את הנימוק. הנימוקים מובאים במילים של סוכן התכנון."
    )
    return "\n\n".join(parts) + "\n"


def group_message(plan: dict[str, Any], scenario: Scenario, world: World) -> str:
    """What everybody may read: where, when and who. No money, no limits and no reasons."""
    typed = TripPlan.model_validate(plan)
    names, going = {t.id: t.name for t in scenario.travelers}, set(typed.traveler_ids)

    def who(ids: Sequence[str]) -> str:
        if missing := [names[t] for t in typed.traveler_ids if t not in ids]:
            return f" ({', '.join(names[t] for t in typed.traveler_ids if t in ids)})" if len(missing) > 1 else f" (בלי {missing[0]})"
        return ""

    trip, place = scenario.trip, world.rules.destinations[typed.destination]
    lines = [f"נוסעים ל{place.name}! {_day(trip.start_date)} עד {_day(trip.end_date)}", ""]
    for ticket in typed.transport:
        item = world.transport[ticket.transport_id]
        lines.append(f"- {_day(ticket.date)}: {item.name}, {item.depart}-{item.arrive}{who(ticket.traveler_ids)}")
    for stay in typed.lodging:
        rooms = "; ".join(" ו".join(names[t] for t in room.traveler_ids if t in going) for room in stay.rooms)
        lines.append(f"- {world.hotels[stay.hotel_id].name}. חדרים: {rooms}")
    for day in typed.days:
        if day.items:
            lines += ["", f"{_day(day.date)}:"]
        for visit in sorted(day.items, key=lambda v: v.start):
            name = world.activities[visit.activity_id].name
            lines.append(f"- {visit.start}-{visit.end} {name}{who(visit.traveler_ids)}")
    return "\n".join(lines) + "\n"
