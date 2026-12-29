"""Stage 1 evidence: whatever the agent answered is on disk, untouched, before anything reads it."""

import asyncio
import hashlib
import json

import pytest
from pydantic_ai.messages import ModelResponse, TextPart, ThinkingPart
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.usage import RequestUsage

from trip_quest.baseline import PACKAGE, allocate_run, execute_run, render_prompt

SCENARIOS = ["s1", "s2", "s3", "s4"]


def model(answer="{}", error=None, during=None):
    def respond(messages, info):
        if during:
            during()
        if error:
            raise error
        return ModelResponse(
            parts=[ThinkingPart("hmm"), TextPart(answer)],
            usage=RequestUsage(input_tokens=5, output_tokens=3),
            finish_reason="stop",
        )

    return FunctionModel(respond, model_name="fake")


def run(tmp_path, **kwargs):
    run_dir = allocate_run(tmp_path, "fake", "s2")
    asyncio.run(execute_run(model(**kwargs), "הפרומפט", run_dir, settings={"max_tokens": 10}, facts={"scenario": "s2"}))
    return run_dir


def test_answer_is_saved_exactly_even_when_it_is_not_json(tmp_path):
    answer = "לא הצלחתי\r\n{ broken json, \n\n"
    run_dir = run(tmp_path, answer=answer)
    assert (run_dir / "output.txt").read_bytes() == answer.encode("utf-8")


def test_raw_response_keeps_every_part_and_the_usage(tmp_path):
    raw = json.loads((run(tmp_path) / "response_raw.json").read_text(encoding="utf-8"))
    assert [part["part_kind"] for part in raw["parts"]] == ["thinking", "text"]
    assert raw["usage"]["output_tokens"] == 3


def test_checksums_match_the_saved_evidence(tmp_path):
    run_dir = run(tmp_path)
    listed = dict(reversed(line.split("  ")) for line in (run_dir / "sha256.txt").read_text("utf-8").splitlines())
    assert set(listed) == {"request.json", "output.txt", "response_raw.json"}
    for name, digest in listed.items():
        assert hashlib.sha256((run_dir / name).read_bytes()).hexdigest() == digest


def test_request_facts_are_saved_before_the_call(tmp_path):
    run_dir = allocate_run(tmp_path, "fake", "s2")
    seen = []
    asyncio.run(
        execute_run(
            model(during=lambda: seen.append(json.loads((run_dir / "request.json").read_text("utf-8")))),
            "הפרומפט", run_dir, settings={"max_tokens": 10}, facts={"scenario": "s2"},
        )
    )
    assert seen[0]["scenario"] == "s2"
    assert seen[0]["settings"] == {"max_tokens": 10}
    assert seen[0]["prompt_sha256"] == hashlib.sha256("הפרומפט".encode()).hexdigest()


def test_failed_call_keeps_its_run_number_and_its_error(tmp_path):
    with pytest.raises(TimeoutError):
        run(tmp_path, error=TimeoutError("too slow"))
    first = tmp_path / "fake" / "s2" / "run-01"
    assert json.loads((first / "error.json").read_text("utf-8"))["type"] == "TimeoutError"
    assert allocate_run(tmp_path, "fake", "s2").name == "run-02"


def test_a_run_never_writes_over_an_earlier_one(tmp_path):
    run_dir = run(tmp_path, answer="first")
    with pytest.raises(FileExistsError):
        asyncio.run(execute_run(model("second"), "p", run_dir, settings={"max_tokens": 10}, facts={}))
    assert (run_dir / "output.txt").read_text("utf-8") == "first"


def test_a_gap_in_the_numbers_is_never_refilled(tmp_path):
    for _ in range(3):
        last = allocate_run(tmp_path, "fake", "s2")
    (tmp_path / "fake" / "s2" / "run-01").rmdir()
    assert (last.name, allocate_run(tmp_path, "fake", "s2").name) == ("run-03", "run-04")


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_prompt_holds_the_whole_data_package_word_for_word(scenario):
    prompt = render_prompt(scenario)
    for path in [PACKAGE / "scenarios" / f"{scenario}.json", *sorted((PACKAGE / "data").glob("*.json"))]:
        assert path.read_text("utf-8").strip() in prompt
    assert "{{" not in prompt


def test_prompt_holds_only_the_scenario_it_was_asked_for():
    prompt = render_prompt("s2")
    others = [json.loads((PACKAGE / "scenarios" / f"{s}.json").read_text("utf-8"))["title"] for s in SCENARIOS if s != "s2"]
    assert not any(title in prompt for title in others)


def test_instructions_are_the_same_for_every_scenario_and_name_none():
    template = render_prompt.__globals__["TEMPLATE"].read_text("utf-8")
    assert not any(s in template for s in [*SCENARIOS, "ETH", "ATH", "LON", "יעל", "דנה", "איתי", "רן"])
