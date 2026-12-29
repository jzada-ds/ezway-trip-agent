"""The submitted stage 1 documents have to match what was really run."""

import hashlib
import json

import pytest

from trip_quest.baseline import RUNS, SOLUTION, TEMPLATE, render_prompt
from trip_quest.cli import PROTOCOL, template_sha256


def test_prompt_document_holds_the_prompt_that_ran():
    assert TEMPLATE.read_text("utf-8").strip() in (SOLUTION / "stage1-single-agent" / "prompt.md").read_text("utf-8")


def test_protocol_locks_the_current_prompt():
    assert template_sha256() in PROTOCOL.read_text("utf-8")


@pytest.mark.parametrize("scenario", ["s2", "s3", "s4"])
def test_saved_input_is_the_rendered_prompt(scenario):
    assert (RUNS / "inputs" / f"{scenario}.txt").read_bytes() == render_prompt(scenario).encode("utf-8")


def test_every_run_used_the_saved_input_and_is_unchanged():
    for request in RUNS.glob("*/*/run-*/request.json"):
        facts = json.loads(request.read_text("utf-8"))
        saved = (RUNS / "inputs" / f"{facts['scenario']}.txt").read_bytes()
        assert facts["prompt_sha256"] == hashlib.sha256(saved).hexdigest(), request
        for line in (request.parent / "sha256.txt").read_text("utf-8").splitlines():
            digest, name = line.split("  ")
            assert hashlib.sha256((request.parent / name).read_bytes()).hexdigest() == digest, request
