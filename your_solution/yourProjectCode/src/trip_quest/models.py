"""Typed shapes of the official data package, the scenarios and the trip plan."""

from __future__ import annotations

import re
from datetime import date as Date
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictFloat, StrictInt, StringConstraints, model_validator

Clock = Annotated[str, StringConstraints(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")]
Weekday = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
WEEKDAYS: tuple[Weekday, ...] = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
RoomType = Literal["single", "double"]
FactId = Annotated[str, AfterValidator(lambda text: text.strip().strip("[]").strip())]
"""Fact sheets print ids as [id], and a model may copy the brackets."""
Relaxable = Literal["budget", "passport", "abroad_only", "everyone_travels"]

_SINGLE_DEPARTURE = re.compile(r"יציאה אחת ביום, (\d\d:\d\d)")


def minutes(clock: str) -> int:
    return int(clock[:2]) * 60 + int(clock[3:])


def clock(total: int) -> str:
    return f"{total // 60:02d}:{total % 60:02d}"


class _Data(BaseModel):
    model_config = ConfigDict(frozen=True)


# --- the data package ---------------------------------------------------------------------------------------------


class Transport(_Data):
    id: str
    city: str
    direction: Literal["outbound", "return"]
    mode: Literal["flight", "bus"]
    name: str
    depart: Clock
    arrive: Clock
    price_pp: int
    days: tuple[Weekday, ...]

    @property
    def weekdays(self) -> set[int]:
        return {WEEKDAYS.index(d) for d in self.days}


class Hotel(_Data):
    id: str
    city: str
    name: str
    steps: int
    quiet: bool
    room_price_per_night: dict[RoomType, int]
    notes: str = ""


class Activity(_Data):
    id: str
    city: str
    name: str
    category: str
    price_pp: int
    duration_min: int
    days: tuple[Weekday, ...]
    open: Clock
    close: Clock
    hours_override: dict[Weekday, tuple[Clock, Clock]]
    steps: int
    quiet: bool
    vegetarian_ok: bool | None
    notes: str = ""

    @property
    def weekdays(self) -> set[int]:
        return {WEEKDAYS.index(d) for d in self.days}

    @property
    def fixed_start(self) -> int | None:
        """The only departure of the day, which the package states in words and not in a field."""
        found = _SINGLE_DEPARTURE.search(self.notes)
        return minutes(found[1]) if found else None

    def hours_on(self, day: Date) -> tuple[int, int] | None:
        """Opening and closing time in minutes, or None when closed."""
        if day.weekday() not in self.weekdays:
            return None
        opens, closes = self.hours_override.get(WEEKDAYS[day.weekday()], (self.open, self.close))
        return minutes(opens), minutes(closes)


class PassportRule(_Data):
    type: Literal["schengen", "valid_through_stay"]
    min_validity_months_after_departure: int = 0


class Destination(_Data):
    name: str
    abroad: bool
    transfer_min: int
    local_transport_pp_per_day: int
    passport: PassportRule | None
    documents: tuple[str, ...]


class Document(_Data):
    name: str
    fee_pp_ils: int


class Timing(_Data):
    flight_checkin_buffer_min: int
    bus_buffer_min: int


class Rules(_Data):
    room_types: dict[RoomType, int]
    timing: Timing
    destinations: dict[str, Destination]
    documents: dict[str, Document]


# --- a scenario ---------------------------------------------------------------------------------------------------


class Traveler(_Data):
    id: str
    name: str
    passport_expires: Date
    max_steps: int | None
    dietary: str | None
    personal_budget_ils: int | None
    wishes: tuple[str, ...]
    notes: str = ""


class Trip(_Data):
    start_date: Date
    end_date: Date

    @model_validator(mode="after")
    def _in_order(self) -> Trip:
        if self.end_date <= self.start_date:
            raise ValueError("the trip has to end after it starts")
        return self


class Scenario(_Data):
    scenario_id: str
    title: str
    story: str = ""
    trip: Trip
    group_budget_ils: int
    abroad_only: bool
    destinations_allowed: tuple[str, ...]
    travelers: tuple[Traveler, ...]

    @property
    def nights(self) -> int:
        return (self.trip.end_date - self.trip.start_date).days

    @property
    def by_id(self) -> dict[str, Traveler]:
        return {t.id: t for t in self.travelers}


# --- what an agent decides ----------------------------------------------------------------------------------------


class _Choice(BaseModel):
    """Only choices. Prices, end times, dates of tickets, documents and totals are filled in by code."""

    model_config = ConfigDict(extra="forbid")


class Ticket(_Choice):
    transport_id: str
    traveler_ids: list[str]


class Room(_Choice):
    room_type: RoomType
    traveler_ids: list[str]


class Stay(_Choice):
    hotel_id: str
    rooms: list[Room]


class Visit(_Choice):
    date: Date
    activity_id: str
    start: Clock
    traveler_ids: list[str]


class Draft(_Choice):
    destination: str
    traveler_ids: list[str]
    transport: list[Ticket]
    lodging: list[Stay]
    visits: list[Visit]


# --- what an agent says about its decisions ------------------------------------------------------------------------

ClaimKind = Literal[
    "uses",
    "skips",
    "left_out",
    "closed",
    "not_allowed",
    "arrives_at",
    "leaves_by",
    "costs",
    "over_group_budget",
    "over_personal_cap",
    "has_wish",
]
_CLAIM_NEEDS: dict[str, tuple[str, ...]] = {
    "uses": ("item_ids",),
    "skips": ("traveler_id", "item_ids"),
    "left_out": ("item_ids",),
    "closed": ("item_ids", "date"),
    "not_allowed": ("traveler_id", "item_ids"),
    "arrives_at": ("traveler_id",),
    "leaves_by": ("traveler_id",),
    "over_group_budget": ("item_ids",),
    "over_personal_cap": ("traveler_id", "item_ids"),
    "has_wish": ("traveler_id", "wish"),
}


class Claim(_Choice):
    """One statement that code can check against the plan and the data."""

    kind: ClaimKind
    traveler_id: str | None = None
    item_ids: list[str] = Field(default_factory=list)
    date: Date | None = None
    wish: str | None = None

    @model_validator(mode="after")
    def _complete(self) -> Claim:
        if missing := [name for name in _CLAIM_NEEDS.get(self.kind, ()) if not getattr(self, name)]:
            raise ValueError(f"a {self.kind} claim needs {' and '.join(missing)}")
        return self


class Tradeoff(_Choice):
    traveler_id: str | None = None
    issue: str
    decision: str
    reason: str
    claims: list[Claim] = Field(min_length=1)

    @property
    def text(self) -> str:
        return f"{self.issue}. {self.decision}. {self.reason}"


class WishOutcome(_Choice):
    traveler_id: str
    wish: str
    met: bool
    item_ids: list[str]
    """What in the plan answers the wish. Empty when it is not met."""


class Narrative(_Choice):
    tradeoffs: list[Tradeoff]
    wishes: list[WishOutcome]


# --- the official output format -----------------------------------------------------------------------------------


class PlannedTicket(BaseModel):
    transport_id: str
    date: Date
    traveler_ids: list[str]


class PlannedStay(BaseModel):
    hotel_id: str
    check_in: Date
    check_out: Date
    rooms: list[Room]


class PlannedItem(BaseModel):
    activity_id: str
    start: Clock
    end: Clock
    traveler_ids: list[str]


class PlannedDay(BaseModel):
    date: Date
    items: list[PlannedItem]


class PlannedDocument(BaseModel):
    doc_id: str
    traveler_ids: list[str]


class Budget(BaseModel):
    total: StrictInt | StrictFloat
    by_category: dict[str, StrictInt | StrictFloat] = Field(default_factory=dict)


class PlannedTradeoff(BaseModel):
    traveler_id: str | None = None
    issue: str
    decision: str
    reason: str


class TripPlan(BaseModel):
    """One complete plan: a `feasible` answer, or one alternative of an `infeasible` one."""

    scenario_id: str | None = None
    status: Literal["feasible"] | None = None
    relaxes: list[Relaxable] | None = None
    destination: str
    traveler_ids: list[str]
    transport: list[PlannedTicket]
    lodging: list[PlannedStay]
    days: list[PlannedDay]
    documents: list[PlannedDocument]
    budget: Budget
    tradeoffs: list[PlannedTradeoff] = Field(default_factory=list)

    def to_official(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=True)
