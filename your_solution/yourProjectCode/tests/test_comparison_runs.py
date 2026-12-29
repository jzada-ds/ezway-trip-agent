"""The recorded runs of the three-way comparison: one version of the code, one kind of billing for each question."""

import hashlib
import json

import pytest

from trip_quest.config import EVALUATION

LOCK = EVALUATION / "COMPARISON.sha256"
BILLING = {"scenarios": "subscription", "new_scenarios": "api"}
RUNS = sorted(p.parent for p in (EVALUATION / "comparison").glob("*/*/*/*/run-*/result.json"))
if not RUNS:
    pytest.skip("no recorded runs yet", allow_module_level=True)


@pytest.mark.parametrize("run", RUNS, ids=lambda p: "/".join(p.parts[-5:]))
def test_every_call_used_the_locked_code_and_is_unchanged(run):
    series, arm, model, scenario = run.parts[-5:-1]
    calls = [run] if arm == "single" else sorted((run / "calls").iterdir())
    assert calls
    for call in calls:
        request = json.loads((call / "request.json").read_text("utf-8"))
        assert request["code_sha256"] == LOCK.read_text("utf-8").strip(), call
        assert (request["arm"], request["model"], request["scenario"]) == (arm, model, scenario)
        assert request["billing"] == BILLING[series]
        if (call / "sha256.txt").exists():  # a call that was stopped has none
            for line in (call / "sha256.txt").read_text("utf-8").splitlines():
                digest, name = line.split("  ")
                assert hashlib.sha256((call / name).read_bytes()).hexdigest() == digest, call / name
