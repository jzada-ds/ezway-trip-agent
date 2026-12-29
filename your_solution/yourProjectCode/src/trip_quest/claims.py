"""Checks what an agent says about a plan. A plan can keep every rule while the reasons given for it are false."""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable
from typing import NamedTuple

from trip_quest.models import (
    Activity,
    Claim,
    Hotel,
    Narrative,
    PlannedDay,
    PlannedItem,
    PlannedStay,
    PlannedTicket,
    Scenario,
    Tradeoff,
    Transport,
    TripPlan,
    clock,
)
from trip_quest.rules import Cost, Violation, destination_violations, leave_by, money, price, ready_at
from trip_quest.world import World

ITEM_ID = re.compile(r"\b[A-Z]+(?:-[A-Z0-9]+)+\b")
_MONEY = r"(?:ש[\"״'׳]ח|₪|שקל)"
_DATE = re.compile(
    rf"\b20\d\d-\d\d-\d\d\b|\b\d{{1,2}}[./]\d{{1,2}}(?:[./](?:20)?\d\d)?\b(?!:|\s*(?:אלף|{_MONEY}))"
)
_CLOCK = re.compile(r"\b(\d{1,2}):(\d\d)\b")
_AMOUNT = re.compile(rf"(₪\s*)?(\d[\d,]*(?:\.\d+)?)(?:\s*(אלף))?(?:\s*({_MONEY}|מדרגות|דקות))?")
_PREFERENCE = re.compile(r"\b(?:ש|ו)?(?:רוצ(?:ה|ים|ות)|מעדיפ(?:ה|ים|ות)?|מעדיף|ביקש(?:ה|ו)?|אוהב(?:ת|ים|ות)?)\b")


class Verdict(NamedTuple):
    holds: bool
    evidence: str
    """The facts in Hebrew, with every number the claim can support."""


def numbers_in(text: str) -> set[str]:
    """Clock times, amounts of money, steps and minutes, in one spelling. Dates, ids and small counts are left out."""
    text = _DATE.sub(" ", ITEM_ID.sub(" ", text))
    found = {f"{int(h):02d}:{m}" for h, m in _CLOCK.findall(text)}
    for sign, digits, thousands, unit in _AMOUNT.findall(_CLOCK.sub(" ", text)):
        amount = round(float(digits.replace(",", "")) * (1000 if thousands else 1))
        if unit in ("מדרגות", "דקות"):
            found.add(f"{amount} {unit}")
        elif sign or unit or thousands or "," in digits or (amount >= 100 and not 2000 <= amount < 2100):
            found.add(f"{amount:,}")
    return found


def _find(item: str, world: World) -> Transport | Hotel | Activity | None:
    return world.transport.get(item) or world.hotels.get(item) or world.activities.get(item)


def _users(plan: TripPlan, item: str) -> dict[str, list[tuple[PlannedDay, PlannedItem] | None]]:
    """Who uses an item, and for an activity also when."""
    found: dict[str, list] = {}
    for ticket in plan.transport:
        if ticket.transport_id == item:
            found |= {t: [None] for t in ticket.traveler_ids}
    for stay in plan.lodging:
        if stay.hotel_id == item:
            found |= {t: [None] for room in stay.rooms for t in room.traveler_ids}
    for day in plan.days:
        for visit in day.items:
            if visit.activity_id == item:
                for traveler in visit.traveler_ids:
                    found.setdefault(traveler, []).append((day, visit))
    return found


def cost_with(plan: TripPlan, scenario: Scenario, world: World, items: Iterable[str], traveler: str | None) -> Cost:
    """What the plan would cost if this traveler, or everyone, also used these items.

    A ticket replaces the one in the same direction, a hotel takes the traveler's whole room, an activity is added.
    When all of them already go to the activity, it's one more visit.
    """
    changed = plan.model_copy(deep=True)
    people = [traveler] if traveler else list(plan.traveler_ids)
    for item_id in items:
        item = _find(item_id, world)
        if isinstance(item, Transport):
            for ticket in changed.transport:
                known = world.transport.get(ticket.transport_id)
                if known and known.direction == item.direction:
                    ticket.traveler_ids = [t for t in ticket.traveler_ids if t not in people]
            changed.transport.append(
                PlannedTicket(transport_id=item.id, date=scenario.trip.start_date, traveler_ids=people)
            )
        elif isinstance(item, Hotel):
            for stay in list(changed.lodging):
                moving = [room for room in stay.rooms if set(room.traveler_ids) & set(people)]
                stay.rooms = [room for room in stay.rooms if room not in moving]
                changed.lodging.append(
                    PlannedStay(hotel_id=item.id, check_in=stay.check_in, check_out=stay.check_out, rooms=moving)
                )
        elif isinstance(item, Activity):
            joining = [t for t in people if t not in _users(plan, item.id)] or people
            visit = PlannedItem(activity_id=item.id, start=item.open, end=item.close, traveler_ids=joining)
            changed.days.append(PlannedDay(date=scenario.trip.start_date, items=[visit]))
    return price(changed, scenario, world)


def _describe(item: Transport | Hotel | Activity, plan: TripPlan) -> str:
    if isinstance(item, Transport):
        return f"{item.id} ({item.name}), {item.depart}-{item.arrive}, {money(item.price_pp)} לאדם"
    if isinstance(item, Hotel):
        prices = item.room_price_per_night
        rooms = f"ללילה: יחיד {money(prices['single'])}, זוגי {money(prices['double'])}"
        return f"{item.id} ({item.name}), {item.steps} מדרגות, {rooms}"
    times = {f"{d.date} {v.start}-{v.end}" for d in plan.days for v in d.items if v.activity_id == item.id}
    planned = f", בתוכנית: {', '.join(sorted(times))}" if times else ", לא בתוכנית"
    return f"{item.id} ({item.name}), {item.steps} מדרגות, {item.duration_min} דקות, {money(item.price_pp)} לאדם{planned}"


class _Judge:
    def __init__(self, plan: TripPlan, scenario: Scenario, world: World) -> None:
        self.plan, self.scenario, self.world = plan, scenario, world

    def who(self, traveler: str) -> str:
        return self.scenario.by_id[traveler].name

    def judge(self, claim: Claim) -> Verdict:
        if claim.traveler_id and claim.traveler_id not in self.scenario.by_id:
            return Verdict(False, f"אין מטייל כזה בתרחיש: {claim.traveler_id}")
        places = self.world.rules.destinations if claim.kind == "not_allowed" else ()
        if unknown := [i for i in claim.item_ids if _find(i, self.world) is None and i not in places]:
            return Verdict(False, f"לא קיים בחבילה: {', '.join(unknown)}")
        return getattr(self, claim.kind)(claim)

    def each(self, claim: Claim, test) -> Verdict:
        """The claim has to hold for every item it names."""
        results = [test(item) for item in claim.item_ids]
        return Verdict(all(r.holds for r in results), "; ".join(r.evidence for r in results))

    def _taking_part(self, claim: Claim, item: str) -> set[str]:
        """Everyone who uses the item, on the claimed date when there is one."""
        users = _users(self.plan, item).items()
        return {t for t, visits in users if claim.date is None or any(v and v[0].date == claim.date for v in visits)}

    def uses(self, claim: Claim) -> Verdict:
        def test(item: str) -> Verdict:
            now = self._taking_part(claim, item)
            holds = claim.traveler_id in now if claim.traveler_id else bool(now)
            return Verdict(holds, self._attendance(item, now, claim))

        return self.each(claim, test)

    def skips(self, claim: Claim) -> Verdict:
        def test(item: str) -> Verdict:
            now = self._taking_part(claim, item)
            return Verdict(bool(now) and claim.traveler_id not in now, self._attendance(item, now, claim))

        return self.each(claim, test)

    def _attendance(self, item: str, now: Collection[str], claim: Claim) -> str:
        names = ", ".join(self.who(t) for t in self.scenario.by_id if t in now) or "אף אחד"
        when = f" ב-{claim.date}" if claim.date else ""
        return f"{_describe(_find(item, self.world), self.plan)}. משתתפים{when}: {names}"

    def left_out(self, claim: Claim) -> Verdict:
        return self.each(
            claim, lambda i: Verdict(not _users(self.plan, i), _describe(_find(i, self.world), self.plan))
        )

    def closed(self, claim: Claim) -> Verdict:
        def test(item_id: str) -> Verdict:
            item = _find(item_id, self.world)
            if not isinstance(item, Activity):
                return Verdict(False, f"{item_id} אינו פעילות עם שעות פתיחה")
            hours = item.hours_on(claim.date)
            state = f"פתוחה {clock(hours[0])}-{clock(hours[1])}" if hours else "סגורה"
            return Verdict(hours is None, f"{item.id} ({item.name}) {state} ב-{claim.date}")

        return self.each(claim, test)

    def not_allowed(self, claim: Claim) -> Verdict:
        person = self.scenario.by_id[claim.traveler_id]

        def test(item_id: str) -> Verdict:
            item = _find(item_id, self.world)
            if item is None:  # a destination
                found = destination_violations(item_id, [person.id], self.scenario, self.world)
                blocked = [v for v in found if v.code == "passport"]
                name = self.world.rules.destinations[item_id].name
                fine = f"{name}: הדרכון של {person.name}, בתוקף עד {person.passport_expires}, מספיק"
                return Verdict(bool(blocked), blocked[0].message if blocked else fine)
            steps = getattr(item, "steps", 0)
            too_many = person.max_steps is not None and steps > person.max_steps
            meat = isinstance(item, Activity) and item.category == "food" and not item.vegetarian_ok
            unsuitable = person.dietary == "vegetarian" and meat
            limit = "ללא מגבלה" if person.max_steps is None else f"עד {person.max_steps} מדרגות"
            facts = f"{item_id}: {steps} מדרגות, {person.name} {limit}"
            if isinstance(item, Activity) and item.category == "food":
                facts += f". {'לא מתאים' if meat else 'מתאים'} לצמחונים"
            return Verdict(too_many or unsuitable, facts)

        return self.each(claim, test)

    def _ticket(self, traveler: str, direction: str) -> Transport | None:
        tickets = (self.world.transport.get(t.transport_id) for t in self.plan.transport if traveler in t.traveler_ids)
        return next((t for t in tickets if t and t.direction == direction), None)

    def arrives_at(self, claim: Claim) -> Verdict:
        ticket, name = self._ticket(claim.traveler_id, "outbound"), self.who(claim.traveler_id)
        if ticket is None:
            return Verdict(False, f"ל{name} אין כרטיס הלוך")
        ready = clock(ready_at(ticket, self.world))
        transfer = self.world.rules.destinations[ticket.city].transfer_min
        way = f"ועוד {transfer} דקות העברה"
        return Verdict(True, f"{ticket.id} נוחת או מגיע ב-{ticket.arrive}, {way}, ו{name} במלון מ-{ready}")

    def leaves_by(self, claim: Claim) -> Verdict:
        ticket, name = self._ticket(claim.traveler_id, "return"), self.who(claim.traveler_id)
        if ticket is None:
            return Verdict(False, f"ל{name} אין כרטיס חזור")
        leave = clock(leave_by(ticket, self.world))
        timing, place = self.world.rules.timing, self.world.rules.destinations[ticket.city]
        buffer = timing.flight_checkin_buffer_min if ticket.mode == "flight" else timing.bus_buffer_min
        way = f"פחות {buffer} דקות המתנה ו-{place.transfer_min} דקות העברה"
        return Verdict(True, f"{ticket.id} יוצא ב-{ticket.depart}, {way}, ו{name} צריך/ה לצאת מהמלון עד {leave}")

    def costs(self, claim: Claim) -> Verdict:
        if claim.item_ids:
            return self.each(claim, lambda i: Verdict(True, _describe(_find(i, self.world), self.plan)))
        cost = price(self.plan, self.scenario, self.world)
        if claim.traveler_id is None:
            return Verdict(True, f"עלות התוכנית: {money(cost.total)}")
        if claim.traveler_id not in cost.per_traveler:
            return Verdict(False, f"{self.who(claim.traveler_id)} לא בתוכנית")
        return Verdict(True, f"העלות של {self.who(claim.traveler_id)}: {money(cost.per_traveler[claim.traveler_id])}")

    def _change(self, claim: Claim) -> tuple[Cost, Cost] | Verdict:
        elsewhere = [i for i in claim.item_ids if _find(i, self.world).city != self.plan.destination]
        if elsewhere:
            return Verdict(False, f"לא ביעד של התוכנית: {', '.join(elsewhere)}")
        if claim.traveler_id and claim.traveler_id not in self.plan.traveler_ids:
            return Verdict(False, f"{self.who(claim.traveler_id)} לא בתוכנית")
        after = cost_with(self.plan, self.scenario, self.world, claim.item_ids, claim.traveler_id)
        return price(self.plan, self.scenario, self.world), after

    def over_group_budget(self, claim: Claim) -> Verdict:
        change = self._change(claim)
        if isinstance(change, Verdict):
            return change
        before, after = change
        limit = self.scenario.group_budget_ils
        facts = f"התוכנית עולה {money(before.total)}. עם {', '.join(claim.item_ids)}: {money(after.total)}"
        return Verdict(after.total > limit, f"{facts}. {_against(after.total, limit)}")

    def over_personal_cap(self, claim: Claim) -> Verdict:
        change = self._change(claim)
        if isinstance(change, Verdict):
            return change
        name, limit = self.who(claim.traveler_id), self.scenario.by_id[claim.traveler_id].personal_budget_ils
        if limit is None:
            return Verdict(False, f"ל{name} אין תקרה אישית")
        before, after = (c.per_traveler[claim.traveler_id] for c in change)
        facts = f"{name} משלם/ת {money(before)}. עם {', '.join(claim.item_ids)}: {money(after)}"
        return Verdict(after > limit, f"{facts}. {_against(after, limit)}")

    def has_wish(self, claim: Claim) -> Verdict:
        wishes = self.scenario.by_id[claim.traveler_id].wishes
        listed = f"הרצונות של {self.who(claim.traveler_id)} בתרחיש: {', '.join(wishes) or 'אין'}"
        return Verdict(claim.wish in wishes, listed)


def _against(amount, limit: int) -> str:
    side = "חריגה של" if amount > limit else "נשארים"
    return f"הגבול הוא {money(limit)}, {side} {money(abs(limit - amount))}"


def check_claim(claim: Claim, plan: TripPlan, scenario: Scenario, world: World) -> Verdict:
    return _Judge(plan, scenario, world).judge(claim)


def _check_tradeoff(n: int, tradeoff: Tradeoff, known: set[str], judge: _Judge) -> list[Violation]:
    found, supported, place = [], set(known), f"פשרה {n}"
    people = (tradeoff.traveler_id,) if tradeoff.traveler_id else ()
    for claim in tradeoff.claims:
        verdict = judge.judge(claim)
        supported |= numbers_in(verdict.evidence)
        if not verdict.holds:
            message = f"{place}: הטענה {claim.kind} לא נכונה. {verdict.evidence}"
            found.append(Violation("false_claim", message, people, tuple(claim.item_ids), claim.date))
    if extra := sorted(numbers_in(tradeoff.text) - supported):
        message = f"{place}: אין טענה שתומכת במספרים {', '.join(extra)}. נתמכים: {', '.join(sorted(supported))}"
        found.append(Violation("unsupported_number", message, people))
    named = {i for claim in tradeoff.claims for i in claim.item_ids}
    if extra := sorted(set(ITEM_ID.findall(tradeoff.text)) - named):
        message = f"{place}: אין טענה על {', '.join(extra)}"
        found.append(Violation("unsupported_item", message, people, tuple(extra)))
    if _PREFERENCE.search(tradeoff.text) and not any(c.kind == "has_wish" for c in tradeoff.claims):
        message = f"{place}: מיוחסת העדפה בלי טענת has_wish. לבדוק מי ביקש ומה"
        found.append(Violation("preference_without_source", message, people, severity="quality"))
    return found


def _check_wishes(narrative: Narrative, judge: _Judge) -> list[Violation]:
    found = []
    wanted = {(t.id, w) for t in judge.scenario.travelers if t.id in judge.plan.traveler_ids for w in t.wishes}
    explained = {(c.traveler_id, c.wish) for t in narrative.tradeoffs for c in t.claims if c.kind == "has_wish"}
    for outcome in narrative.wishes:
        key, items = (outcome.traveler_id, outcome.wish), tuple(outcome.item_ids)
        people = (outcome.traveler_id,)
        if key not in wanted:
            message = f"הרצון '{outcome.wish}' של {outcome.traveler_id} לא מופיע בתרחיש"
            found.append(Violation("wish_unknown", message, people))
            continue
        unused = [i for i in items if outcome.traveler_id not in _users(judge.plan, i)]
        if outcome.met and (unused or not items):
            message = f"הרצון '{outcome.wish}' של {judge.who(outcome.traveler_id)} מסומן כממומש"
            message += f", אבל לא משתתפים ב-{', '.join(unused)}" if unused else ", בלי פריט מהתוכנית"
            found.append(Violation("wish_not_shown", message, people, items))
        if not outcome.met and key not in explained:
            message = f"הרצון '{outcome.wish}' של {judge.who(outcome.traveler_id)} לא מומש, ואין פשרה שמסבירה את זה"
            found.append(Violation("wish_unexplained", message, people))
    for traveler, wish in sorted(wanted - {(w.traveler_id, w.wish) for w in narrative.wishes}):
        message = f"אין התייחסות לרצון '{wish}' של {judge.who(traveler)}"
        found.append(Violation("wish_missing", message, (traveler,)))
    return found


def check_narrative(narrative: Narrative, plan: TripPlan, scenario: Scenario, world: World) -> list[Violation]:
    """Everything false, unsupported or missing in the reasons given for a plan."""
    judge = _Judge(plan, scenario, world)
    limits = [scenario.group_budget_ils, *(t.personal_budget_ils for t in scenario.travelers if t.personal_budget_ils)]
    known = numbers_in(" ".join(money(x) for x in [price(plan, scenario, world).total, *limits]))
    known |= {f"{t.max_steps} מדרגות" for t in scenario.travelers if t.max_steps is not None}
    found = []
    for n, tradeoff in enumerate(narrative.tradeoffs, 1):
        found += _check_tradeoff(n, tradeoff, known, judge)
    return found + _check_wishes(narrative, judge)
