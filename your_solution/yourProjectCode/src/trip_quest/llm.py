"""The only module that knows about model providers.

Two kinds of billing exist and the caller must name one of them:

* `api`: a pay-per-token key. Every request passes the budget gate in `BudgetedModel`.
* `subscription`: the developer's own Claude plan through Claude Code. Usage is logged, no API budget is touched.

Nothing here switches from one to the other. A failure in one is raised to the caller.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import MutableMapping
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal, get_args

from pydantic_ai.exceptions import ModelOverloadedError, ModelRateLimitError
from pydantic_ai.messages import ModelMessage, ModelMessagesTypeAdapter, ModelResponse
from pydantic_ai.models import Model, ModelRequestParameters
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.settings import ModelSettings
from pydantic_core import to_json

from trip_quest.ledger import BudgetLedger
from trip_quest.pricing import UnknownPrice, actual_cost, worst_case_cost

Billing = Literal["api", "subscription"]

ANTHROPIC_API_URL = "https://api.anthropic.com"
WAITS = (20, 40, 60)
"""Seconds to wait when the API is busy. Each new attempt is a request of its own, with its own reservation."""
_REQUEST_OVERHEAD_TOKENS = 2000
"""Room for the text the provider adds around a request, such as tool-use instructions."""


class ConfigurationError(ValueError):
    pass


class UngatedRequest(RuntimeError):
    """This way of calling the provider would skip the budget gate."""


def scrub_environment(environ: MutableMapping[str, str]) -> None:
    """Drop every Claude and Anthropic variable from this process, so a child can't pick up another login.

    This edits the mapping it is given and nothing else: the user's Windows variables stay as they are.
    """
    for name in list(environ):
        if name.upper().startswith(("ANTHROPIC", "CLAUDE")):
            del environ[name]


def _usage_dict(response: ModelResponse) -> dict[str, Any]:
    return {k: v for k, v in asdict(response.usage).items() if v and k != "cost"}


def _single_attempt(settings: ModelSettings | None) -> ModelSettings:
    settings = {**(settings or {}), "max_retries": 0}
    if not settings.get("max_tokens"):
        raise ConfigurationError("Every request needs `max_tokens`, or its cost has no upper bound.")
    return settings  # type: ignore[return-value]


class _GatedModel(WrapperModel):
    """A model whose only way to the provider is `request`."""

    def __init__(self, wrapped: Model, ledger: BudgetLedger, *, run_id: str) -> None:
        super().__init__(wrapped)
        self.ledger = ledger
        self.run_id = run_id

    @asynccontextmanager
    async def request_stream(self, *args: Any, **kwargs: Any):  # type: ignore[override]
        raise UngatedRequest("Streaming is not metered.")
        yield

    async def batch_create(self, *args: Any, **kwargs: Any):  # type: ignore[override]
        raise UngatedRequest("Batches are not metered.")

    async def compact_messages(self, *args: Any, **kwargs: Any):  # type: ignore[override]
        raise UngatedRequest("Compaction is not metered.")


class BudgetedModel(_GatedModel):
    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        settings = _single_attempt(model_settings)
        # A token is at least one byte, so the size of the request in bytes is an upper bound on its tokens.
        size = len(ModelMessagesTypeAdapter.dump_json(messages)) + len(to_json(model_request_parameters, fallback=str))
        worst = worst_case_cost(
            self.model_name,
            max_input_tokens=size + _REQUEST_OVERHEAD_TOKENS,
            max_output_tokens=settings["max_tokens"],
        )
        for wait in (*WAITS, None):
            reservation = self.ledger.reserve(worst, run_id=self.run_id, model=self.model_name)
            try:
                response = await self.wrapped.request(messages, settings, model_request_parameters)
                break
            except (ModelRateLimitError, ModelOverloadedError) as error:
                self.ledger.fail(reservation, error=type(error).__name__)
                if wait is None:
                    raise
                await asyncio.sleep(wait)
            except BaseException as error:
                self.ledger.fail(reservation, error=type(error).__name__)
                raise
        if response.usage.unmeasured_requests or not response.usage.has_values():
            self.ledger.fail(reservation, error="no usage reported")
        else:
            self.ledger.settle(
                reservation, actual_cost(self.model_name, response.usage), usage=_usage_dict(response)
            )
        return response


class SubscriptionLoggedModel(_GatedModel):
    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        response = await self.wrapped.request(messages, _single_attempt(model_settings), model_request_parameters)
        try:
            equivalent = actual_cost(self.model_name, response.usage)
        except UnknownPrice:
            equivalent = None
        self.ledger.record_subscription(
            run_id=self.run_id, model=self.model_name, equivalent=equivalent, usage=_usage_dict(response)
        )
        return response


def require_key(environ: MutableMapping[str, str] = os.environ) -> str:
    if key := environ.get("ANTHROPIC_API_KEY"):
        return key
    raise ConfigurationError("`billing=api` needs ANTHROPIC_API_KEY in the environment.")


def connect(
    model_name: str,
    *,
    billing: Billing,
    ledger: BudgetLedger,
    run_id: str,
    environ: MutableMapping[str, str] = os.environ,
    claude_config_dir: Path | None = None,
) -> _GatedModel:
    """Build a metered model for one run."""
    if billing not in get_args(Billing):
        raise ConfigurationError(f"`billing` must be one of {get_args(Billing)}, not {billing!r}.")

    if billing == "api":
        from anthropic import AsyncAnthropic
        from pydantic_ai.models.anthropic import AnthropicModel
        from pydantic_ai.providers.anthropic import AnthropicProvider

        key = require_key(environ)
        client = AsyncAnthropic(api_key=key, base_url=ANTHROPIC_API_URL, max_retries=0)
        return BudgetedModel(
            AnthropicModel(model_name, provider=AnthropicProvider(anthropic_client=client)), ledger, run_id=run_id
        )

    from pydantic_ai.models.claude_agent import ClaudeAgentModel, ClaudeAgentModelSettings
    from pydantic_ai.providers.claude_agent import ClaudeAgentProvider

    if claude_config_dir is None:
        raise ConfigurationError("`billing=subscription` needs its own Claude Code configuration folder.")
    scrub_environment(environ)
    # Claude Code tells the model which folder it runs in, so give it one that says nothing about this project.
    workdir = claude_config_dir.parent / "workdir"
    workdir.mkdir(parents=True, exist_ok=True)
    provider = ClaudeAgentProvider(cwd=workdir)
    settings = ClaudeAgentModelSettings(claude_agent_config_dir=str(claude_config_dir))
    return SubscriptionLoggedModel(
        ClaudeAgentModel(model_name, provider=provider, settings=settings), ledger, run_id=run_id
    )
