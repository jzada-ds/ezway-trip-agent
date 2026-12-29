"""The submitted stage 3 files have to match what each agent really received and returned."""

import hashlib
import json

import pytest

from trip_quest.auditor import auditor_input
from trip_quest.baseline import SOLUTION
from trip_quest.cases import load_case
from trip_quest.planner import planner_input
from trip_quest.stage3 import (
    AGENT_LOCK,
    AGENT_RUNS,
    PROMPTS,
    auditor_task,
    official_files,
    official_test,
    planner_task,
    prompt_sha256,
)

FOLDER = SOLUTION / "stage3-agents"
AGENTS = ["auditor", "planner"]
SECTIONS = [
    "## תפקיד",
    "## קלט",
    "## פלט (מובנה",
    "## כלים ונתונים שמותר לו להשתמש בהם",
    "## מה אסור לו (גבולות - Guardrails)",
    "## האם הוא רשאי לפסול (וטו)?",
    "## מה למדתי",
    "## הוראות לסוכן (הפרומפט)",
]


@pytest.mark.parametrize("agent", AGENTS)
def test_the_document_has_every_section_and_the_prompt_that_ran(agent):
    text = (FOLDER / agent / "agent.md").read_text("utf-8")
    assert [s for s in SECTIONS if s not in text] == []
    assert (PROMPTS / f"{agent}.md").read_text("utf-8").strip() in text
    assert f"{prompt_sha256(agent)}  {agent}" in AGENT_LOCK.read_text("utf-8")


@pytest.mark.parametrize("agent", AGENTS)
def test_the_submitted_input_and_output_are_the_saved_first_run(agent):
    given, returned = official_files(agent)
    assert json.loads((FOLDER / agent / "test_input.json").read_text("utf-8")) == given
    assert json.loads((FOLDER / agent / "test_output.json").read_text("utf-8")) == returned


def test_the_auditor_really_received_this_input():
    saved = AGENT_RUNS / "auditor" / official_test("auditor") / "run-01" / "input.txt"
    assert saved.read_text("utf-8") == auditor_input(auditor_task(load_case(official_test("auditor"))))


def test_the_planner_really_received_this_input():
    test = official_test("planner")
    saved = AGENT_RUNS / "planner" / test / "run-01" / "round-1" / "input.txt"
    assert saved.read_text("utf-8") == planner_input(planner_task(test))


@pytest.mark.parametrize("agent", AGENTS)
def test_every_exam_run_used_the_locked_prompt_and_is_unchanged(agent):
    folders = [p.parent for p in (AGENT_RUNS / agent).glob("**/request.json") if "practice" not in str(p)]
    assert folders
    for folder in folders:
        assert json.loads((folder / "request.json").read_text("utf-8"))["prompt_sha256"] == prompt_sha256(agent), folder
        for line in (folder / "sha256.txt").read_text("utf-8").splitlines():
            digest, name = line.split("  ")
            assert hashlib.sha256((folder / name).read_bytes()).hexdigest() == digest, folder / name
