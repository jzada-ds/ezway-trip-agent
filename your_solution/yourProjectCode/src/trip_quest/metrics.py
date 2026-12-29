"""What is measured, for every architecture alike. Locked by evaluation/PROTOCOL.md before the first agent run.

Numbers are reported side by side and never added up to one score, because any weights would be our own opinion.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
from datetime import timedelta
from typing import Any

from trip_quest.models import Scenario, TripPlan, minutes
from trip_quest.rules import leave_by, ready_at
from trip_quest.world import World


def _in_quiet_hotel(plan: TripPlan, traveler: str, world: World) -> bool:
    stays = [s.hotel_id for s in plan.lodging for r in s.rooms if traveler in r.traveler_ids]
    return bool(stays) and all(world.hotels[h].quiet for h in stays)


def _has_category(category: str) -> Callable[[TripPlan, str, World], bool]:
    def test(plan: TripPlan, traveler: str, world: World) -> bool:
        mine = (v.activity_id for day in plan.days for v in day.items if traveler in v.traveler_ids)
        return any(world.activities[a].category == category for a in mine)

    return test


WISH_TESTS: dict[str, Callable[[TripPlan, str, World], bool]] = {
    # The same tests the official validator uses for its warnings.
    "שקט": _in_quiet_hotel,
    "טבע": _has_category("nature"),
    "חיי לילה": _has_category("nightlife"),
}


def wishes(plan: TripPlan, scenario: Scenario, world: World) -> list[dict[str, str]]:
    """Each wish as `met`, `explained` (a tradeoff of that traveler names it) or `silent`."""
    found = []
    for traveler in scenario.travelers:
        if traveler.id not in plan.traveler_ids:
            continue
        for wish in traveler.wishes:
            told = any(
                t.traveler_id == traveler.id and wish in f"{t.issue} {t.decision} {t.reason}" for t in plan.tradeoffs
            )
            status = "met" if WISH_TESTS[wish](plan, traveler.id, world) else "explained" if told else "silent"
            found.append({"traveler_id": traveler.id, "wish": wish, "status": status})
    return found


def quality(plan: TripPlan, scenario: Scenario, world: World) -> dict[str, float]:
    going = plan.traveler_ids
    full = [scenario.trip.start_date + timedelta(days=n) for n in range(1, scenario.nights)]
    visits = [(day.date, v) for day in plan.days for v in day.items]
    busy = {(date, t) for date, v in visits for t in v.traveler_ids}
    each = Counter((t, v.activity_id) for _, v in visits for t in v.traveler_ids)
    hours = sum((minutes(v.end) - minutes(v.start)) / 60 * len(v.traveler_ids) for _, v in visits)
    ready, leave = {}, {}
    for ticket in plan.transport:
        item = world.transport[ticket.transport_id]
        for t in ticket.traveler_ids:
            (ready if item.direction == "outbound" else leave)[t] = (
                ready_at(item, world) if item.direction == "outbound" else leave_by(item, world)
            )
    there = [(scenario.nights * 1440 + leave[t] - ready[t]) / 60 for t in going]
    return {
        "full_traveler_days": len(full) * len(going),
        "idle_traveler_days": sum((date, t) not in busy for date in full for t in going),
        "shared_full_days": sum(any(d == date and set(going) <= set(v.traveler_ids) for d, v in visits) for date in full),
        "distinct_activities": len({v.activity_id for _, v in visits}),
        "repeat_visits": sum(n - 1 for n in each.values()),
        "activity_hours_per_traveler": round(hours / len(going), 1),
        "hours_at_destination": round(sum(there) / len(there), 1),
    }


BETTER_WHEN_LOWER = ("idle_traveler_days", "repeat_visits")
BETTER_WHEN_HIGHER = ("shared_full_days", "distinct_activities", "activity_hours_per_traveler", "hours_at_destination")


def _seconds(duration: str | float | None) -> float:
    """Pydantic writes a duration as ISO 8601, for example PT1M20.1S."""
    if not isinstance(duration, str):
        return float(duration or 0)
    total, number = 0.0, ""
    for char in duration.removeprefix("PT"):
        if char in "HMS":
            total += float(number) * {"H": 3600, "M": 60, "S": 1}[char]
            number = ""
        else:
            number += char
    return total


def usage_of_response(response: dict[str, Any]) -> dict[str, float]:
    return usage_of([response])


def usage_of(messages: Sequence[dict[str, Any]]) -> dict[str, float]:
    """Requests, tokens and model time over the saved messages of one run. Output tokens include the thinking."""
    responses = [m for m in messages if m["kind"] == "response"]
    return {
        "requests": len(responses),
        "input_tokens": sum(r["usage"]["input_tokens"] for r in responses),
        "output_tokens": sum(r["usage"]["output_tokens"] for r in responses),
        "thinking_tokens": sum(r["usage"].get("output_reasoning_tokens") or 0 for r in responses),
        "model_seconds": round(sum(_seconds(r.get("duration")) for r in responses), 1),
    }


def separated(ours: Sequence[float], theirs: Sequence[float]) -> bool:
    """Whether every run of one group is better than every run of the other. Anything less is called no difference."""
    return max(ours) < min(theirs) or max(theirs) < min(ours)
