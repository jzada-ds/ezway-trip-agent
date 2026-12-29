"""The recorded runs of the team: one version of the code, and nothing touched since."""

import hashlib
import json

import pytest

from trip_quest import analysis
from trip_quest.answers import official_verdict
from trip_quest.config import EVALUATION
from trip_quest.orchestrator import Result

LOCK = EVALUATION / "TEAM.sha256"
RUNS = sorted(p.parent for p in (EVALUATION / "team_runs").glob("*/*/run-*/result.json"))
if not RUNS:
    pytest.skip("no recorded runs yet", allow_module_level=True)


def read(path):
    return json.loads(path.read_text("utf-8"))


@pytest.mark.parametrize("run", RUNS, ids=lambda p: "/".join(p.parts[-3:]))
def test_every_call_used_the_locked_code_and_is_unchanged(run):
    calls = sorted((run / "calls").iterdir())
    assert calls
    for call in calls:
        assert read(call / "request.json")["code_sha256"] == LOCK.read_text("utf-8").strip(), call
        for line in (call / "sha256.txt").read_text("utf-8").splitlines():
            digest, name = line.split("  ")
            assert hashlib.sha256((call / name).read_bytes()).hexdigest() == digest, call / name


@pytest.mark.parametrize("run", RUNS, ids=lambda p: "/".join(p.parts[-3:]))
def test_the_trace_is_the_messages_and_the_official_verdict_still_holds(run):
    trace, messages = read(run / "trace.json"), (run / "messages.jsonl").read_text("utf-8").splitlines()
    assert [e["summary"] for e in trace] == [json.loads(m)["summary"] for m in messages]
    if (run / "trip_plan.json").exists():
        result = Result(read(run / "result.json")["status"], read(run / "trip_plan.json"), trace)
        assert official_verdict(result, analysis.load_scenario(run.parent.name)) == read(run / "official.json")
