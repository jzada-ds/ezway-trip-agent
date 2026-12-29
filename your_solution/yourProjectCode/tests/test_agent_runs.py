import asyncio
import hashlib
import json

import pytest
from pydantic import BaseModel
from pydantic_ai import Agent, NativeOutput, UnexpectedModelBehavior
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from trip_quest.agent_runs import run_agent


class Answer(BaseModel):
    value: int


def replies(*texts):
    left = list(texts)
    return FunctionModel(lambda messages, info: ModelResponse(parts=[TextPart(left.pop(0))]))


def go(agent, model, folder, **options):
    folder.mkdir()
    return asyncio.run(run_agent(agent, "שאלה", folder, model=model, settings={"max_tokens": 100}, facts={"case": "x"}, **options))


def read(path):
    return json.loads(path.read_text("utf-8"))


def test_every_file_of_a_run_is_saved_with_its_checksum(tmp_path):
    folder = tmp_path / "run-01"
    agent = Agent(output_type=NativeOutput(Answer), instructions="הוראות")
    result = go(agent, replies('{"value": 3}'), folder)
    assert result.output.value == 3
    assert read(folder / "output.json") == {"value": 3}
    assert (folder / "input.txt").read_text("utf-8") == "שאלה"
    request = read(folder / "request.json")
    assert request["case"] == "x" and request["settings"] == {"max_tokens": 100}
    assert read(folder / "messages.json")[0]["instructions"] == "הוראות"
    assert read(folder / "usage.json")["requests"] == 1 and "wall_seconds" in read(folder / "usage.json")
    lines = dict(reversed(x.split("  ")) for x in (folder / "sha256.txt").read_text("utf-8").splitlines())
    for name in ("request.json", "response-01.json", "output.json", "messages.json", "usage.json", "input.txt"):
        assert lines[name] == hashlib.sha256((folder / name).read_bytes()).hexdigest()


def test_an_answer_that_breaks_the_schema_is_kept_and_counted(tmp_path):
    folder = tmp_path / "run-01"
    agent = Agent(output_type=NativeOutput(Answer), retries=2)
    go(agent, replies("לא JSON", '{"value": 3}'), folder)
    assert "לא JSON" in (folder / "response-01.json").read_text("utf-8")
    assert (folder / "response-02.json").exists()
    assert read(folder / "usage.json")["requests"] == 2 and read(folder / "usage.json")["schema_retries"] == 1


def test_a_run_that_never_gives_a_valid_answer_is_saved_as_failed(tmp_path):
    folder = tmp_path / "run-01"
    agent = Agent(output_type=NativeOutput(Answer), retries=1)
    with pytest.raises(UnexpectedModelBehavior):
        go(agent, replies("א", "ב", "ג"), folder)
    assert read(folder / "error.json")["type"] == "OutputRetriesExceeded"
    assert (folder / "response-02.json").exists() and not (folder / "output.json").exists()
    assert (folder / "sha256.txt").exists() and read(folder / "usage.json")["requests"] == 2


def test_tool_calls_are_part_of_the_record(tmp_path):
    folder = tmp_path / "run-01"
    agent = Agent()

    @agent.tool_plain
    def price(item: str) -> int:
        return 731

    turns = [ModelResponse(parts=[ToolCallPart("price", {"item": "X"})]), ModelResponse(parts=[TextPart("731")])]
    go(agent, FunctionModel(lambda messages, info: turns.pop(0)), folder)
    assert '"tool_name": "price"' in (folder / "response-01.json").read_text("utf-8")
    usage = read(folder / "usage.json")
    assert usage["tool_calls"] == {"price": 1} and usage["schema_retries"] == 0


def test_a_run_folder_is_never_reused(tmp_path):
    folder = tmp_path / "run-01"
    agent = Agent()
    go(agent, replies("א"), folder)
    with pytest.raises(FileExistsError):
        asyncio.run(run_agent(agent, "ב", folder, model=replies("ב"), settings={"max_tokens": 9}, facts={}))
