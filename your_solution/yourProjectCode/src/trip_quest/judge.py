"""Measures how accurate an explanation is, the same way for every architecture. Not part of the travel system.

The judge only suspects. A statement counts as false after a second reader compared it with the facts.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from pathlib import Path
from typing import Literal, NamedTuple

from pydantic import BaseModel
from pydantic_ai import Agent, ModelRetry, NativeOutput, RunContext

from trip_quest.explanations import Sentence
from trip_quest.facts import as_text
from trip_quest.models import FactId

PROMPT = Path(__file__).parent / "prompts" / "judge.md"
PASSES = ("claude-sonnet-5-6", "claude-haiku-5-5")
"""Two readings by different models. A sentence is suspected if either one calls it false."""
EFFORT = "medium"
MAX_TOKENS = 32_000


class SentenceVerdict(BaseModel):
    n: int
    facts: list[FactId]
    why: str
    verdict: Literal["true", "false", "not_checkable"]


class Judgement(BaseModel):
    verdicts: list[SentenceVerdict]


class Material(NamedTuple):
    facts: dict[str, str]
    sentences: list[Sentence]


def numbered(sentences: Sequence[Sentence]) -> str:
    return "\n".join(f"{s.n}. ({s.place}) {s.text}" for s in sentences)


def material_text(material: Material) -> str:
    return f"# העובדות\n\n{as_text(material.facts)}\n\n# הטקסט לבדיקה\n\n{numbered(material.sentences)}"


def judge_agent() -> Agent[Material, Judgement]:
    agent = Agent(
        output_type=NativeOutput(Judgement),
        instructions=PROMPT.read_text("utf-8"),
        deps_type=Material,
        retries=2,
    )

    @agent.output_validator
    def complete(ctx: RunContext[Material], output: Judgement) -> Judgement:
        expected, given = [s.n for s in ctx.deps.sentences], [v.n for v in output.verdicts]
        if given != expected:
            missing = sorted(set(expected) - set(given))
            raise ModelRetry(f"נדרש פסק אחד לכל משפט, לפי הסדר. חסרים: {missing}. התקבלו {len(given)} מתוך {len(expected)}.")
        for v in output.verdicts:
            if v.verdict == "false" and not (v.why and v.facts and set(v.facts) <= set(ctx.deps.facts)):
                raise ModelRetry(f"משפט {v.n}: פסק `false` צריך הסבר ומזהי עובדות שקיימים ברשימה.")
        return output

    return agent


def tally(
    sentences: Sequence[Sentence], passes: Sequence[Sequence[str]], confirmed: Collection[int]
) -> dict[str, int]:
    """Counts for one answer. `confirmed` are the suspected sentences that the second reader found to be false."""
    per_sentence = {s.n: {verdicts[i] for verdicts in passes} for i, s in enumerate(sentences)}
    suspected = {n for n, v in per_sentence.items() if "false" in v}
    if extra := set(confirmed) - suspected:
        raise ValueError(f"not suspected by the judge: {sorted(extra)}")
    checked = {n for n, v in per_sentence.items() if v != {"not_checkable"}}
    reasons = {s.n for s in sentences if not s.place.startswith("הסבר")}
    return {
        "sentences": len(sentences),
        "checked": len(checked),
        "suspected": len(suspected),
        "false": len(confirmed),
        "reasons_checked": len(checked & reasons),
        "reasons_false": len(set(confirmed) & reasons),
    }
