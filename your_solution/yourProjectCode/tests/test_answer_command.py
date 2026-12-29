"""`trip-quest answer`: choose, or say it in words, confirm, and only then plan."""

import json

import pytest
from team import Script, approve, proposal

from trip_quest import cli
from trip_quest.baseline import PACKAGE
from trip_quest.decision import Change, apply_changes
from trip_quest.world import World, scenario_from

RAW = json.loads((PACKAGE / "scenarios" / "s4.json").read_text("utf-8"))
PAID = ["--billing", "subscription", "--model", "m"]
HOME = {"changes": [{"kind": "allow_israel"}], "not_covered": "ביקשת מלון עם בריכה, ואי אפשר להבטיח את זה"}


@pytest.fixture(autouse=True)
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "LEDGER", tmp_path / "ledger.jsonl")
    monkeypatch.setattr(cli, "DECISIONS", tmp_path / "decisions")
    cli.main(["budget", "init"])
    return tmp_path


def scripted(monkeypatch, **answers):
    script = Script(**answers)
    monkeypatch.setattr(cli, "_connector", lambda args, ledger, name: script.connect)
    return script


def read(path):
    return json.loads(path.read_text("utf-8"))


def test_a_number_needs_no_model(project, capsys):
    assert cli.main(["answer", "s4", "--choose", "2"]) == 0
    folder = project / "decisions" / "s4" / "choice" / "run-01"
    assert read(folder / "decision.json")["answer"] == "2" and read(folder / "trip_plan.json")["destination"] == "ETH"
    assert "feasible" in capsys.readouterr().out


def test_words_are_shown_back_and_nothing_is_planned_before_she_confirms(project, monkeypatch, capsys):
    script = scripted(monkeypatch, travel_agent=[HOME])
    assert cli.main(["answer", "s4", "--text", "אפשר בארץ, עם בריכה", *PAID]) == 0
    out, folder = capsys.readouterr().out, project / "decisions" / "s4" / "words" / "run-01"
    assert "מוותרים על הדרישה" in out and "בריכה" in out and "--confirm" in out
    assert "נשאר כמו שהיה:" in out and "- אף אחד לא מחדש דרכון" in out and "לא טופל" not in out
    assert not (folder / "decision.json").exists() and script.order == ["travel_agent"]


def test_after_she_confirms_the_team_plans_the_changed_scenario(project, monkeypatch, capsys):
    scripted(monkeypatch, travel_agent=[HOME])
    cli.main(["answer", "s4", "--text", "אפשר בארץ, עם בריכה", *PAID])
    folder = project / "decisions" / "s4" / "words" / "run-01"
    scenario = scenario_from(apply_changes(RAW, [Change(kind="allow_israel")]))
    choice = {"destination": "ETH", "fixed_cost_cap": 12000, "brief": "שקט", "reason": "היעד הפתוח היחיד"}
    plan = proposal(scenario, World.load(PACKAGE / "data"), "ETH")
    scripted(monkeypatch, travel_agent=[choice], planner=[plan], auditor=[approve])
    assert cli.main(["answer", "s4", "--confirm", str(folder), *PAID]) == 0
    saved = read(folder / "decision.json")
    assert saved["status"] == "feasible" and saved["answer"] == "אפשר בארץ, עם בריכה" and "בריכה" in saved["not_covered"]
    assert (folder / "plan" / "messages.jsonl").exists() and read(folder / "scenario.json")["abroad_only"] is False
    assert cli.main(["answer", "s4", "--confirm", str(folder), *PAID]) == 1  # a decision is made once
    assert "already" in capsys.readouterr().err


def test_an_answer_that_was_not_understood_can_not_be_confirmed(project, monkeypatch, capsys):
    scripted(monkeypatch, travel_agent=[{"changes": [], "not_covered": "לא ברור על מה מוותרים"}])
    cli.main(["answer", "s4", "--text", "לא יודעת", *PAID])
    assert "--confirm" not in capsys.readouterr().out
    folder = project / "decisions" / "s4" / "words" / "run-01"
    assert cli.main(["answer", "s4", "--confirm", str(folder), *PAID]) == 1


def test_words_need_an_explicit_billing(project, capsys):
    assert cli.main(["answer", "s4", "--text", "אפשר בארץ"]) == 1
    assert "--billing" in capsys.readouterr().err


def test_an_answer_that_needs_a_model_waits_its_turn_like_any_run(project, monkeypatch):
    from contextlib import asynccontextmanager

    turns = []

    @asynccontextmanager
    async def turn(folder, most):
        turns.append(most)
        yield

    monkeypatch.setattr(cli, "slot", turn)
    scripted(monkeypatch, travel_agent=[HOME])
    cli.main(["answer", "s4", "--choose", "2"])
    assert turns == []
    cli.main(["answer", "s4", "--text", "אפשר בארץ, עם בריכה", *PAID])
    assert turns == [3]
