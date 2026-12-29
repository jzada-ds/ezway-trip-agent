"""A scripted team for tests: the real flow, the real checks and the real files, with prepared answers for models."""

from __future__ import annotations

import json
import re
from collections import defaultdict

from plans import bare_draft, bare_narrative
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel


def prompt_of(messages) -> str:
    return "\n".join(p.content for m in messages for p in m.parts if p.part_kind == "user-prompt")


CUT = "the answer that ran out of room"


def approve(messages):
    return review(messages)


def reject(word, remedy="reword", fact="trip"):
    """The auditor contradicts every sentence with this word in it."""
    return lambda messages: review(messages, word, remedy, fact)


def review(messages, word=None, remedy="reword", fact="trip"):
    findings = []
    for n, text in re.findall(r"^(\d+)\. (\(.*)$", prompt_of(messages), re.M):
        wrong = word is not None and word in text
        findings.append(
            {
                "n": int(n),
                "fact_ids": [fact],
                "finding": "זה לא מה שכתוב בעובדות" if wrong else "",
                "status": "contradicted" if wrong else "supported",
                "remedy": remedy if wrong else "none",
            }
        )
    return {"findings": findings, "concerns": []}


def proposal(scenario, world, destination, going=None, **changes):
    draft = bare_draft(scenario, world, destination, going).model_dump(mode="json")
    return {"draft": draft | changes, "narrative": bare_narrative(scenario, going)}


class Script:
    """Answers by agent, in order. A callable gets the messages, an exception is raised. Everything the models were shown is kept."""

    def __init__(self, **answers):
        self.left = {agent: list(turns) for agent, turns in answers.items()}
        self.seen = defaultdict(list)
        self.order = []
        self.limits = defaultdict(list)

    def connect(self, agent, run_id):
        def reply(messages, info):
            self.seen[agent].append(messages)
            self.order.append(agent)
            self.limits[agent].append((info.model_settings or {}).get("max_tokens"))
            if not self.left.get(agent):
                raise AssertionError(f"{agent} was asked once too often:\n{prompt_of(messages)[-600:]}")
            turn = self.left[agent].pop(0)
            if turn is CUT:
                return ModelResponse(parts=[TextPart('{"dra')], finish_reason="length")
            if isinstance(turn, Exception):
                raise turn
            turn = turn(messages) if callable(turn) else turn
            return ModelResponse(parts=[TextPart(json.dumps(turn, ensure_ascii=False, default=str))])

        return FunctionModel(reply)

    def prompts(self, agent):
        return [prompt_of(m) for m in self.seen[agent]]

    @property
    def unused(self):
        return {agent: turns for agent, turns in self.left.items() if turns}
