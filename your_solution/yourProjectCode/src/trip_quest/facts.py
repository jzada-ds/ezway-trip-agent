"""Everything code knows about a plan, as numbered facts in Hebrew. A reviewer reads these and not the author's word."""

from __future__ import annotations

from datetime import date as Date
from datetime import timedelta

from trip_quest.feasibility import relaxation_options, screen
from trip_quest.models import Activity, Hotel, Scenario, Transport, TripPlan, clock
from trip_quest.rules import destination_violations, leave_by, money, price, ready_at
from trip_quest.world import World

_DAYS = ("שני", "שלישי", "רביעי", "חמישי", "שישי", "שבת", "ראשון")
_CATEGORIES = {
    "transport": "תחבורה",
    "lodging": "לינה",
    "activities": "פעילויות",
    "documents": "מסמכים",
    "local_transport": "תחבורה מקומית",
}
_DIRECTIONS = {"outbound": "הלוך", "return": "חזור"}


def weekday(day: Date) -> str:
    return f"יום {_DAYS[day.weekday()]}"


def _days(scenario: Scenario) -> list[Date]:
    return [scenario.trip.start_date + timedelta(days=n) for n in range(scenario.nights + 1)]


def _yes(value: bool) -> str:
    return "כן" if value else "לא"


def _ticket(item: Transport, world: World) -> str:
    edge = (
        f"פעילות ראשונה אפשרית מ-{clock(max(ready_at(item, world), 0))}"
        if item.direction == "outbound"
        else f"יציאה מהמלון עד {clock(max(leave_by(item, world), 0))}"
    )
    kind = "טיסה" if item.mode == "flight" else "אוטובוס"
    way = f"{_DIRECTIONS[item.direction]}, {kind}, {item.depart}-{item.arrive}"
    return f"{item.name} ({item.city}). {way}, {money(item.price_pp)} לאדם. {edge}"


def _hotel(item: Hotel) -> str:
    prices = item.room_price_per_night
    return (
        f"{item.name} ({item.city}). {item.steps} מדרגות, שקט: {_yes(item.quiet)}. "
        f"מחיר חדר ללילה: יחיד {money(prices['single'])}, זוגי {money(prices['double'])}. {item.notes}"
    ).strip()


def _activity(item: Activity, scenario: Scenario) -> str:
    opening = []
    for day in _days(scenario):
        hours = item.hours_on(day)
        opening.append(f"{weekday(day)} {day}: " + (f"{clock(hours[0])}-{clock(hours[1])}" if hours else "סגור"))
    food = f", מתאים לצמחונים: {_yes(bool(item.vegetarian_ok))}" if item.category == "food" else ""
    return (
        f"{item.name} ({item.city}). סוג: {item.category}, {money(item.price_pp)} לאדם, {item.duration_min} דקות, "
        f"{item.steps} מדרגות, שקט: {_yes(item.quiet)}{food}. {'; '.join(opening)}. {item.notes}"
    ).strip()


def _passport_blocks(destination: str, traveler: str, scenario: Scenario, world: World) -> bool:
    return any(v.code == "passport" for v in destination_violations(destination, [traveler], scenario, world))


def _general(scenario: Scenario, world: World) -> dict[str, str]:
    trip = scenario.trip
    facts = {
        "trip": f"{weekday(trip.start_date)} {trip.start_date} עד {weekday(trip.end_date)} {trip.end_date}, "
        f"{scenario.nights} לילות, {len(scenario.travelers)} מטיילים בתרחיש",
        "budget": f"תקציב הקבוצה: {money(scenario.group_budget_ils)}. חו\"ל בלבד: {_yes(scenario.abroad_only)}",
    }
    for t in scenario.travelers:
        cap = "אין" if t.personal_budget_ils is None else money(t.personal_budget_ils)
        steps = "אין" if t.max_steps is None else f"עד {t.max_steps}"
        facts[t.id] = (
            f"{t.name}. רצונות בתרחיש: {', '.join(t.wishes) or 'אין'}. צמחוני/ת: {_yes(t.dietary == 'vegetarian')}. "
            f"מגבלת מדרגות: {steps}. תקרה אישית: {cap}. דרכון בתוקף עד {t.passport_expires}"
        )
    for result in screen(scenario, world):
        place = world.rules.destinations[result.destination]
        documents = [f"{world.rules.documents[d].name} {money(world.rules.documents[d].fee_pp_ils)}" for d in place.documents]
        floor = "" if result.floor_total is None else f" עלות מינימלית לכולם בלי פעילויות: {money(result.floor_total)}."
        verdict = "לא נפסל" if result.open else "נפסל: " + "; ".join(v.message for v in result.violations)
        blocked = [t.name for t in scenario.travelers if _passport_blocks(result.destination, t.id, scenario, world)]
        entry = f"הדרכון לא מספיק ל: {', '.join(blocked)}" if blocked else "הדרכון של כל המטיילים מספיק"
        facts[result.destination] = (
            f"{place.name}. בחו\"ל: {_yes(place.abroad)}. {entry}. העברה למלון: {place.transfer_min} דקות. "
            f"תחבורה מקומית: {money(place.local_transport_pp_per_day)} לאדם ליום. "
            f"מסמכים: {', '.join(documents) or 'אין'}.{floor} {verdict}"
        )
    if options := relaxation_options(scenario, world):
        lines = []
        for option in options:
            places = ", ".join(world.rules.destinations[s.destination].name for s in option.destinations)
            absent = ", ".join(scenario.by_id[t].name for t in option.leaves_out)
            lines.append(f"{option.relaxes}{f' (בלי {absent})' if absent else ''}: {places}")
        facts["ways_out"] = "אין תוכנית בכל האילוצים. ויתור על אילוץ אחד שלא נפסל: " + "; ".join(lines)
    return facts


def _of_plan(plan: TripPlan, name: str, scenario: Scenario, world: World) -> dict[str, str]:
    cost, going = price(plan, scenario, world), [t for t in scenario.travelers if t.id in plan.traveler_ids]
    parts = ", ".join(f"{_CATEGORIES[k]} {money(v)}" for k, v in cost.by_category.items())
    left = scenario.group_budget_ils - cost.total
    absent = [t.name for t in scenario.travelers if t not in going]
    facts = {
        f"{name}.cost": f"יעד: {world.rules.destinations[plan.destination].name}. "
        f"נוסעים: {', '.join(t.name for t in going)}. לא נוסעים: {', '.join(absent) or 'אין'}. "
        f"משחרר: {', '.join(plan.relaxes or []) or 'כלום'}. סך הכול {money(cost.total)}: {parts}. "
        + (f"נשארו {money(left)} מתקציב הקבוצה" if left >= 0 else f"חריגה של {money(-left)} מתקציב הקבוצה")
    }
    visits = [(day.date, visit) for day in plan.days for visit in day.items]
    for t in going:
        amount, cap = cost.per_traveler[t.id], t.personal_budget_ils
        room = next(
            (
                f"{stay.hotel_id}, חדר {'זוגי' if room.room_type == 'double' else 'יחיד'}"
                + "".join(f" עם {scenario.by_id[o].name}" for o in room.traveler_ids if o != t.id and o in scenario.by_id)
                for stay in plan.lodging
                for room in stay.rooms
                if t.id in room.traveler_ids
            ),
            "אין",
        )
        tickets = [x.transport_id for x in plan.transport if t.id in x.traveler_ids]
        free = [d for d in _days(scenario)[1:-1] if not any(d == day and t.id in v.traveler_ids for day, v in visits)]
        margin = "" if cap is None else f" מתוך תקרה של {money(cap)}, נשארו {money(cap - amount)}"
        facts[f"{name}.{t.id}"] = (
            f"{t.name}: עלות {money(amount)}{margin}. לינה: {room}. כרטיסים: {', '.join(tickets)}. "
            f"ימים מלאים בלי פעילות: {', '.join(f'{weekday(d)} {d}' for d in free) or 'אין'}"
        )
    for day in plan.days:
        lines = []
        for visit in sorted(day.items, key=lambda v: v.start):
            item = world.activities.get(visit.activity_id)
            inside = ", ".join(t.name for t in going if t.id in visit.traveler_ids) or "אף אחד"
            outside = ", ".join(t.name for t in going if t.id not in visit.traveler_ids) or "אין"
            title = f"{visit.activity_id} ({item.name if item else 'לא קיים'}) {visit.start}-{visit.end}"
            lines.append(f"{title}. משתתפים: {inside}. לא משתתפים: {outside}")
        facts[f"{name}.{day.date}"] = f"{weekday(day.date)}: " + ("; ".join(lines) or "אין פעילויות")
    used = {v.activity_id for _, v in visits} | {s.hotel_id for s in plan.lodging} | {x.transport_id for x in plan.transport}
    unused = [x.id for group in world.menu(plan.destination) for x in group if x.id not in used]
    facts[f"{name}.unused"] = f"קיים ביעד ולא בתוכנית: {', '.join(unused)}"
    return facts


def fact_sheet(plans: list[TripPlan], scenario: Scenario, world: World) -> dict[str, str]:
    """Facts by id: the scenario, every destination and item, and then each plan as P1, P2 and so on."""
    facts = _general(scenario, world)
    for destination in scenario.destinations_allowed:
        menu = world.menu(destination)
        facts |= {x.id: _ticket(x, world) for x in menu.transport}
        facts |= {x.id: _hotel(x) for x in menu.hotels}
        facts |= {x.id: _activity(x, scenario) for x in menu.activities}
    for n, plan in enumerate(plans, 1):
        facts |= _of_plan(plan, f"P{n}", scenario, world)
    return facts


def as_text(facts: dict[str, str]) -> str:
    return "\n".join(f"[{key}] {text}" for key, text in facts.items())
