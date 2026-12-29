import pytest
from pydantic_ai.usage import RequestUsage

from trip_quest.ledger import USD
from trip_quest.pricing import UnknownPrice, actual_cost, worst_case_cost

SONNET, HAIKU = "claude-sonnet-5-6", "claude-haiku-5-5"
M = 1_000_000


def test_plain_input_and_output():
    assert actual_cost(SONNET, RequestUsage(input_tokens=M, output_tokens=M)) == 12 * USD


def test_cache_reads_and_writes_use_their_own_rates():
    usage = RequestUsage(
        input_tokens=4 * M, cache_read_tokens=M, cache_write_tokens=2 * M, cache_write_1h_tokens=M, output_tokens=0
    )
    # 1M plain at $2, 1M read at $0.10, 1M five-minute write at $2.50, 1M one-hour write at $4
    assert actual_cost(SONNET, usage) == round(8.6 * USD)


def test_haiku_costs_more_when_the_prompt_passes_100k_tokens():
    assert actual_cost(HAIKU, RequestUsage(input_tokens=100_000)) == USD // 100
    assert actual_cost(HAIKU, RequestUsage(input_tokens=100_001)) == 100_001 * USD // 2_000_000


def test_worst_case_is_never_below_any_way_of_billing_the_same_tokens():
    worst = worst_case_cost(SONNET, max_input_tokens=1000, max_output_tokens=500)
    for usage in (
        RequestUsage(input_tokens=1000, output_tokens=500),
        RequestUsage(input_tokens=1000, cache_write_tokens=1000, output_tokens=500),
        RequestUsage(input_tokens=1000, cache_write_tokens=1000, cache_write_1h_tokens=1000, output_tokens=500),
    ):
        assert actual_cost(SONNET, usage) <= worst


def test_model_without_a_verified_price_cannot_be_priced():
    with pytest.raises(UnknownPrice):
        worst_case_cost("claude-imaginary-9", max_input_tokens=1, max_output_tokens=1)
