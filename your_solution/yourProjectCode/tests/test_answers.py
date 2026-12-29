import asyncio
import json

import pytest
from team import Script, approve, proposal

from trip_quest import analysis
from trip_quest.answers import NotReady, official_verdict, publish_answer
from trip_quest.baseline import PACKAGE
from trip_quest.orchestrator import Result, Team
from trip_quest.world import World, load_scenario

RAW = analysis.load_scenario("s3")
WORLD = World.load(PACKAGE / "data")


@pytest.fixture
def good(tmp_path):
    scenario = load_scenario(PACKAGE / "scenarios" / "s3.json")
    choice = {"destination": "ETH", "fixed_cost_cap": 12000, "brief": "שקט", "reason": "מתאים לכולם"}
    script = Script(travel_agent=[choice], planner=[proposal(scenario, WORLD, "ETH")], auditor=[approve])
    return asyncio.run(Team(scenario, WORLD, tmp_path / "run", script.connect, facts={}).run())


def test_a_good_answer_becomes_the_two_official_files(good, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    publish_answer(good, RAW, out)
    assert json.loads((out / "trip_plan_s3.json").read_text("utf-8")) == good.plan
    assert json.loads((out / "trace_s3.json").read_text("utf-8")) == good.trace
    assert official_verdict(good, RAW)["failures"] == []


def test_an_unresolved_run_is_never_published(good, tmp_path):
    with pytest.raises(NotReady):
        publish_answer(Result("unresolved", None, good.trace), RAW, tmp_path)
    assert not list(tmp_path.glob("*.json"))


def test_an_answer_the_official_validator_rejects_is_never_published(good, tmp_path):
    wrong = Result(good.status, good.plan | {"budget": {"total": 1}}, good.trace)
    with pytest.raises(NotReady, match="budget"):
        publish_answer(wrong, RAW, tmp_path)
    assert not list(tmp_path.glob("*.json"))
