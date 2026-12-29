"""What code tells an agent about a plan: prices and broken rules. Facts only, never a suggestion."""

from __future__ import annotations

from collections.abc import Collection

from trip_quest.claims import cost_with
from trip_quest.models import Relaxable, Scenario, TripPlan
from trip_quest.rules import check, money, price
from trip_quest.world import World


class UnknownChoice(ValueError):
    """An item or a traveler that isn't part of this plan. The message is for the agent."""


def _compare(who: str, before, after, limit: int | None) -> str:
    line = f"{who}: עכשיו {money(before)}, אחרי השינוי {money(after)}"
    if limit is None:
        return f"{line}. אין תקרה"
    side = f"חריגה של {money(after - limit)}" if after > limit else f"נשארים {money(limit - after)}"
    return f"{line}. הגבול {money(limit)}, {side}"


def cost_after(plan: TripPlan, scenario: Scenario, world: World, item_ids: list[str], traveler_id: str) -> str:
    """The cost if one traveler, or everyone, also used these items."""
    menu = {x.id for group in world.menu(plan.destination) for x in group}
    if unknown := [i for i in item_ids if i not in menu]:
        raise UnknownChoice(f"לא קיים ביעד של התוכנית: {', '.join(unknown)}")
    if traveler_id and traveler_id not in plan.traveler_ids:
        raise UnknownChoice(f"{traveler_id} לא נוסע. הנוסעים: {', '.join(plan.traveler_ids)}")
    before = price(plan, scenario, world)
    after = cost_with(plan, scenario, world, item_ids, traveler_id or None)
    lines = [_compare("הקבוצה", before.total, after.total, scenario.group_budget_ils)]
    for person in [traveler_id] if traveler_id else plan.traveler_ids:
        traveler = scenario.by_id[person]
        if traveler_id or traveler.personal_budget_ils is not None:
            amounts = before.per_traveler[person], after.per_traveler[person]
            lines.append(_compare(traveler.name, *amounts, traveler.personal_budget_ils))
    return "\n".join(lines)


def quote(plan: TripPlan, scenario: Scenario, world: World, relaxes: Collection[Relaxable] = ()) -> str:
    """The price of a draft for the group and for each traveler, and every rule it breaks."""
    report = check(plan, scenario, world, relaxes=relaxes)
    left = scenario.group_budget_ils - report.cost.total
    lines = [f"סך הכול {money(report.cost.total)} מתוך {money(scenario.group_budget_ils)}, הפרש {money(left)}"]
    for person, amount in report.cost.per_traveler.items():
        cap = scenario.by_id[person].personal_budget_ils
        lines.append(f"{scenario.by_id[person].name}: {money(amount)}" + (f" מתוך {money(cap)}" if cap else ""))
    broken = [f"- {v.message}" for v in report.hard]
    return "\n".join([*lines, "הפרות:" if broken else "אין הפרות", *broken])
