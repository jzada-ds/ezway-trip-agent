"""Verified model prices, in nano-dollars per token (so $1 per million tokens is 1000)."""

from __future__ import annotations

from dataclasses import dataclass

from pydantic_ai.usage import RequestUsage

PRICES_SOURCE = "https://platform.claude.com/docs/en/about-claude/pricing"
PRICES_CHECKED_ON = "2026-12-28"


class UnknownPrice(LookupError):
    """There is no verified price for this model, so its cost can't be bounded."""


@dataclass(frozen=True)
class Price:
    input: int
    cache_write_5m: int
    cache_write_1h: int
    cache_read: int
    output: int


# Each tier applies up to its prompt length. `None` means any length.
_TIERS: dict[str, list[tuple[int | None, Price]]] = {
    "claude-sonnet-5-6": [(None, Price(2000, 2500, 4000, 100, 10_000))],
    "claude-haiku-5-5": [
        (100_000, Price(100, 125, 200, 10, 500)),
        (None, Price(500, 625, 1000, 50, 2500)),
    ],
}


def _price(model: str, prompt_tokens: int) -> Price:
    for limit, price in _TIERS.get(model, []):
        if limit is None or prompt_tokens <= limit:
            return price
    raise UnknownPrice(f"No verified price for {model!r}.")


def worst_case_cost(model: str, *, max_input_tokens: int, max_output_tokens: int) -> int:
    """The most a request can cost: all of its input written to the dearest cache, and all of its output used."""
    price = _price(model, max_input_tokens)
    return max_input_tokens * price.cache_write_1h + max_output_tokens * price.output


def actual_cost(model: str, usage: RequestUsage) -> int:
    # `input_tokens` includes cache reads and writes, and `cache_write_tokens` includes the one-hour writes.
    price = _price(model, usage.input_tokens)
    five_minute_writes = usage.cache_write_tokens - usage.cache_write_1h_tokens
    plain = usage.input_tokens - usage.cache_read_tokens - usage.cache_write_tokens
    return (
        plain * price.input
        + usage.cache_read_tokens * price.cache_read
        + five_minute_writes * price.cache_write_5m
        + usage.cache_write_1h_tokens * price.cache_write_1h
        + usage.output_tokens * price.output
    )
