"""Runs one agent and keeps everything it said, in the order it arrived.

Each response is on disk before Pydantic AI reads it, so an answer that breaks the schema is kept like any other.
"""

from __future__ import annotations

import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic_ai import Agent, capture_run_messages
from pydantic_ai.messages import ModelMessage, ModelMessagesTypeAdapter, ModelResponse
from pydantic_ai.models import Model, ModelRequestParameters
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.run import AgentRunResult
from pydantic_ai.settings import ModelSettings
from pydantic_ai.usage import UsageLimits
from pydantic_core import to_json, to_jsonable_python

from trip_quest.baseline import _write_checksums, _write_json, _write_once
from trip_quest.metrics import usage_of

MAX_REQUESTS = 12
"""One run of one agent, tool calls and schema retries included."""


class RecordingModel(WrapperModel):
    def __init__(self, wrapped: Model, folder: Path) -> None:
        super().__init__(wrapped)
        self.folder = folder
        self.responses: list[ModelResponse] = []

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        response = await self.wrapped.request(messages, model_settings, model_request_parameters)
        self.responses.append(response)
        data = ModelMessagesTypeAdapter.dump_json([response], indent=2)[1:-1].strip()
        _write_once(self.folder / f"response-{len(self.responses):02d}.json", data)
        return response


def _usage(recorder: RecordingModel, messages: list[ModelMessage], seconds: float) -> dict[str, Any]:
    saved = [to_jsonable_python(m) for m in ModelMessagesTypeAdapter.dump_python(recorder.responses, mode="json")]
    calls = Counter(p.tool_name for r in recorder.responses for p in r.parts if p.part_kind == "tool-call")
    retries = sum(p.part_kind.startswith("retry") for m in messages if m.kind == "request" for p in m.parts)
    return usage_of(saved) | {
        "wall_seconds": round(seconds, 1),
        "tool_calls": dict(calls),
        "schema_retries": retries,
    }


async def run_agent[T](
    agent: Agent[Any, T],
    prompt: str,
    folder: Path,
    *,
    model: Model,
    settings: ModelSettings,
    facts: dict[str, Any],
    deps: Any = None,
    max_requests: int = MAX_REQUESTS,
) -> AgentRunResult[T]:
    _write_json(folder / "request.json", {**facts, "settings": settings, "started_at": datetime.now(UTC).isoformat()})
    _write_once(folder / "input.txt", prompt.encode("utf-8"))
    recorder, started = RecordingModel(model, folder), time.monotonic()
    with capture_run_messages() as messages:
        try:
            limits = UsageLimits(request_limit=max_requests)
            result = await agent.run(prompt, model=recorder, model_settings=settings, deps=deps, usage_limits=limits)
            _write_once(folder / "output.json", to_json(result.output, indent=2))
            return result
        except BaseException as error:
            _write_json(folder / "error.json", {"type": type(error).__name__, "message": str(error)})
            raise
        finally:
            _write_json(folder / "usage.json", _usage(recorder, messages, time.monotonic() - started))
            _write_once(folder / "messages.json", ModelMessagesTypeAdapter.dump_json(messages, indent=2))
            _write_checksums(folder)
