"""No request may reach a paid provider without passing the budget gate, and billing is never chosen implicitly."""

import asyncio
import json
import os

import pytest
from pydantic_ai.exceptions import ModelHTTPError, ModelOverloadedError, ModelRateLimitError
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.usage import RequestUsage

from trip_quest import llm
from trip_quest.ledger import USD, BudgetExceeded, BudgetLedger
from trip_quest.llm import (
    BudgetedModel,
    ConfigurationError,
    SubscriptionLoggedModel,
    UngatedRequest,
    connect,
    scrub_environment,
)

SONNET = "claude-sonnet-5-6"


@pytest.fixture
def ledger(tmp_path):
    return BudgetLedger.create(tmp_path / "ledger.jsonl", cap=5 * USD, alert=3 * USD)


def fake(usage=None, error=None, seen=None):
    def respond(messages, info):
        if seen is not None:
            seen.append(info.model_settings)
        if error:
            raise error
        return ModelResponse(parts=[TextPart("hi")], usage=usage or RequestUsage(input_tokens=1000, output_tokens=100))

    return FunctionModel(respond, model_name=SONNET)


def ask(model, settings=None):
    message = ModelRequest.user_text_prompt("שלום")
    return asyncio.run(model.request([message], settings or {"max_tokens": 1000}, ModelRequestParameters()))


def test_successful_request_is_charged_at_its_real_cost(ledger):
    ask(BudgetedModel(fake(), ledger, run_id="r"))
    assert ledger.committed() == 1000 * 2000 + 100 * 10_000


def test_reservation_is_on_disk_before_the_request_leaves(ledger):
    seen = []

    def respond(messages, info):
        seen.append(ledger.committed())
        return ModelResponse(parts=[TextPart("x")], usage=RequestUsage(input_tokens=1, output_tokens=1))

    ask(BudgetedModel(FunctionModel(respond, model_name=SONNET), ledger, run_id="r"))
    assert seen[0] >= 1000 * 10_000


def test_failed_request_stays_charged(ledger):
    with pytest.raises(ModelHTTPError):
        ask(BudgetedModel(fake(error=ModelHTTPError(500, SONNET)), ledger, run_id="r"))
    assert ledger.committed() >= 1000 * 10_000


def test_response_without_usage_stays_charged_in_full(ledger):
    ask(BudgetedModel(fake(usage=RequestUsage(unmeasured_requests=1)), ledger, run_id="r"))
    assert ledger.committed() >= 1000 * 10_000


def test_request_over_the_cap_never_reaches_the_provider(ledger):
    ledger.settle(ledger.reserve(1, run_id="r", model=SONNET), 4_999_000_000, usage={})
    seen = []
    with pytest.raises(BudgetExceeded):
        ask(BudgetedModel(fake(seen=seen), ledger, run_id="r"))
    assert seen == []


def test_provider_retries_are_forced_off(ledger):
    seen = []
    ask(BudgetedModel(fake(seen=seen), ledger, run_id="r"), {"max_tokens": 1000, "max_retries": 5})
    assert seen[0]["max_retries"] == 0


def test_request_without_an_output_limit_is_refused(ledger):
    with pytest.raises(ConfigurationError):
        ask(BudgetedModel(fake(), ledger, run_id="r"), {"temperature": 0})


def test_paths_that_would_skip_the_gate_are_closed(ledger):
    model = BudgetedModel(fake(), ledger, run_id="r")

    async def stream():
        async with model.request_stream([], {}, ModelRequestParameters()):
            pass

    for bypass in (stream(), model.batch_create([]), model.compact_messages(None)):
        with pytest.raises(UngatedRequest):
            asyncio.run(bypass)


def test_subscription_usage_is_logged_and_not_charged(ledger):
    ask(SubscriptionLoggedModel(fake(), ledger, run_id="r"))
    assert ledger.committed() == 0
    assert '"billing": "subscription"' in ledger.path.read_text(encoding="utf-8")


@pytest.mark.parametrize("billing", [None, "", "auto", "API"])
def test_billing_has_to_be_named(ledger, billing):
    with pytest.raises(ConfigurationError):
        connect(SONNET, billing=billing, ledger=ledger, run_id="r", environ={})


def test_api_billing_without_a_key_fails_instead_of_using_another_login(ledger):
    with pytest.raises(ConfigurationError):
        connect(SONNET, billing="api", ledger=ledger, run_id="r", environ={})


def test_api_client_ignores_a_base_url_from_the_environment_and_never_retries(ledger, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://proxy.invalid")
    model = connect(SONNET, billing="api", ledger=ledger, run_id="r", environ={"ANTHROPIC_API_KEY": "test-not-a-key"})
    assert isinstance(model, BudgetedModel)
    client = model.wrapped.client
    assert str(client.base_url).rstrip("/") == "https://api.anthropic.com"
    assert client.max_retries == 0


def test_subscription_never_touches_the_api_even_when_a_key_is_present(ledger, tmp_path):
    environ = {"ANTHROPIC_API_KEY": "test-not-a-key", "PATH": "x"}
    model = connect(
        SONNET, billing="subscription", ledger=ledger, run_id="r", environ=environ, claude_config_dir=tmp_path
    )
    assert isinstance(model, SubscriptionLoggedModel)
    assert model.wrapped.system == "claude-agent"
    assert "ANTHROPIC_API_KEY" not in environ


def test_claude_code_runs_in_an_empty_folder_of_its_own(ledger, tmp_path):
    connect(
        SONNET, billing="subscription", ledger=ledger, run_id="r", environ={}, claude_config_dir=tmp_path / "config"
    )
    assert list((tmp_path / "workdir").iterdir()) == []


def test_subscription_needs_its_own_configuration_folder(ledger):
    with pytest.raises(ConfigurationError):
        connect(SONNET, billing="subscription", ledger=ledger, run_id="r", environ={})


def test_scrubbing_only_changes_the_mapping_it_is_given():
    environ = {"ANTHROPIC_API_KEY": "k", "CLAUDE_CODE_SESSION_ID": "s", "CLAUDECODE": "1", "Path": "p", "TEMP": "t"}
    before = dict(os.environ)
    scrub_environment(environ)
    assert environ == {"Path": "p", "TEMP": "t"}
    assert dict(os.environ) == before


# --- a busy provider -------------------------------------------------------------------------------------------------


def test_a_busy_api_is_asked_again_and_every_attempt_passes_the_gate(ledger, monkeypatch):
    monkeypatch.setattr(llm, "WAITS", (0, 0))
    left = [ModelRateLimitError(SONNET, "slow down"), ModelOverloadedError(SONNET, "busy"), None]

    def respond(messages, info):
        if error := left.pop(0):
            raise error
        return ModelResponse(parts=[TextPart("hi")], usage=RequestUsage(input_tokens=10, output_tokens=10))

    assert ask(BudgetedModel(FunctionModel(respond, model_name=SONNET), ledger, run_id="r")).parts
    events = [json.loads(line)["event"] for line in ledger.path.read_text("utf-8").splitlines()]
    assert events == ["open", "reserve", "fail", "reserve", "fail", "reserve", "settle"]


def test_a_used_up_plan_is_never_asked_again(ledger, monkeypatch):
    monkeypatch.setattr(llm, "WAITS", (0, 0))
    seen = []
    with pytest.raises(ModelRateLimitError):
        ask(SubscriptionLoggedModel(fake(error=ModelRateLimitError(SONNET, "limit"), seen=seen), ledger, run_id="r"))
    assert len(seen) == 1
