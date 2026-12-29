import json

import pytest

from trip_quest import batch, cli
from trip_quest.ledger import USD, BudgetLedger


@pytest.fixture(autouse=True)
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "LEDGER", tmp_path / "ledger.jsonl")
    monkeypatch.setattr(cli, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(cli, "PROTOCOL", tmp_path / "runs" / "PROTOCOL.md")
    return tmp_path


def test_baseline_refuses_to_guess_the_billing(capsys):
    with pytest.raises(SystemExit):
        cli.main(["baseline", "--model", "claude-sonnet-5-6", "--scenarios", "s2"])
    assert "--billing" in capsys.readouterr().err


def test_baseline_without_a_ledger_sends_nothing(project, capsys):
    assert cli.main(["baseline", "--billing", "subscription", "--model", "m", "--scenarios", "s2"]) == 1
    assert "budget init" in capsys.readouterr().err
    assert not (project / "runs" / "m").exists()


def test_baseline_needs_the_protocol_to_be_locked_first(project, capsys):
    cli.main(["budget", "init"])
    assert cli.main(["baseline", "--billing", "subscription", "--model", "m", "--scenarios", "s2"]) == 1
    assert "PROTOCOL.md" in capsys.readouterr().err


def test_baseline_refuses_a_prompt_that_differs_from_the_locked_one(project, capsys):
    cli.main(["budget", "init"])
    cli.PROTOCOL.parent.mkdir()
    cli.PROTOCOL.write_text("prompt sha256: 0000", encoding="utf-8")
    assert cli.main(["baseline", "--billing", "subscription", "--model", "m", "--scenarios", "s2"]) == 1
    assert "changed" in capsys.readouterr().err


def test_budget_report_separates_real_spending_from_plan_usage(project, capsys):
    cli.main(["budget", "init"])
    ledger = BudgetLedger.open(project / "ledger.jsonl", cap=5 * USD, alert=3 * USD)
    ledger.settle(ledger.reserve(USD, run_id="r", model="m"), USD // 4, usage={})
    ledger.record_subscription(run_id="r", model="m", equivalent=USD // 2, usage={"output_tokens": 10})
    capsys.readouterr()
    assert cli.main(["budget", "show"]) == 0
    out = capsys.readouterr().out
    assert "API spending: $0.2500 of $10.00" in out
    assert "Plan usage, API equivalent: $0.5000" in out


def test_analyze_writes_only_derived_files_and_the_summary(project):
    run = project / "runs" / "m" / "s3" / "run-01"
    run.mkdir(parents=True)
    (run / "request.json").write_text("{}", encoding="utf-8")
    (run / "output.txt").write_text("no plan", encoding="utf-8")
    assert cli.main(["analyze"]) == 0
    assert "no readable plan" in (run / "derived" / "analysis.json").read_text("utf-8")
    assert "m/s3/run-01" in (project / "runs" / "RESULTS.md").read_text("utf-8")
    assert (run / "output.txt").read_text("utf-8") == "no plan"


def scripted_team(monkeypatch, tmp_path, copies=1, **more):
    """Replaces the connection to a model, and nothing else."""
    from team import Script, approve, proposal

    from trip_quest.baseline import PACKAGE
    from trip_quest.world import World, load_scenario

    scenario = load_scenario(PACKAGE / "scenarios" / "s3.json")
    choice = {"destination": "ETH", "fixed_cost_cap": 12000, "brief": "שקט", "reason": "מתאים לכולם"}
    plan = proposal(scenario, World.load(PACKAGE / "data"), "ETH")
    answers = {"travel_agent": [choice], "planner": [plan], "auditor": [approve], "solo": [plan], "single": ["תשובה"]}
    script = Script(**{agent: turns * copies for agent, turns in (answers | more).items()})
    monkeypatch.setattr(batch, "connect", lambda model, *, agent, run_id, **_: script.connect(agent, run_id))
    monkeypatch.setattr(batch, "EVERYDAY", tmp_path / "everyday")
    monkeypatch.setattr(batch, "RECORDED", tmp_path / "recorded")
    monkeypatch.setattr(batch, "LOCK", tmp_path / "COMPARISON.sha256")
    monkeypatch.setattr(batch, "SLOTS", tmp_path / "slots")
    monkeypatch.setattr(cli, "OUTPUTS", tmp_path / "outputs")
    (tmp_path / "outputs").mkdir(exist_ok=True)
    return script


RUN = ["run", "--billing", "subscription", "--model", "m", "--scenarios", "s3"]


def test_run_plans_a_scenario_and_publishes_only_when_asked(project, monkeypatch, capsys):
    scripted_team(monkeypatch, project)
    cli.main(["budget", "init"])
    assert cli.main(RUN) == 0
    assert "feasible" in capsys.readouterr().out
    assert (project / "everyday" / "scenarios" / "team" / "m" / "s3" / "run-01" / "trip_plan.json").exists()
    assert not list((project / "outputs").iterdir())
    scripted_team(monkeypatch, project)
    assert cli.main([*RUN, "--publish"]) == 0
    assert {p.name for p in (project / "outputs").iterdir()} == {"trip_plan_s3.json", "trace_s3.json"}


def test_only_the_team_can_be_published(project, monkeypatch, capsys):
    scripted_team(monkeypatch, project)
    cli.main(["budget", "init"])
    assert cli.main([*RUN, "--arms", "solo", "--publish"]) == 1
    assert not list((project / "outputs").iterdir())


def lock(project):
    (project / "COMPARISON.sha256").write_text(cli.code_sha256(), "utf-8")


def test_a_recorded_run_needs_the_code_to_be_locked(project, monkeypatch, capsys):
    scripted_team(monkeypatch, project)
    cli.main(["budget", "init"])
    assert cli.main([*RUN, "--record"]) == 1
    assert "COMPARISON.sha256" in capsys.readouterr().err
    lock(project)
    assert cli.main([*RUN, "--record"]) == 0
    assert (project / "recorded" / "scenarios" / "team" / "m" / "s3" / "run-01" / "messages.jsonl").exists()


def test_every_architecture_runs_from_one_command(project, monkeypatch, capsys):
    script = scripted_team(monkeypatch, project)
    monkeypatch.setattr(cli, "_check_protocol", lambda: None)
    cli.main(["budget", "init"])
    lock(project)
    assert cli.main([*RUN, "--record", "--arms", "single", "solo", "team", "--parallel", "3"]) == 0
    assert not script.unused
    runs = project / "recorded" / "scenarios"
    assert json.loads((runs / "single" / "m" / "s3" / "run-01" / "result.json").read_text("utf-8"))["status"] == "answered"
    assert (runs / "single" / "m" / "s3" / "run-01" / "output.txt").exists()
    for arm in ("solo", "team"):
        assert json.loads((runs / arm / "m" / "s3" / "run-01" / "official.json").read_text("utf-8"))["failures"] == []
        request = next((runs / arm / "m" / "s3" / "run-01" / "calls").glob("*/request.json"))
        assert json.loads(request.read_text("utf-8"))["code_sha256"] == cli.code_sha256()


def test_a_recorded_series_goes_on_from_where_it_stopped(project, monkeypatch, capsys):
    from pydantic_ai.exceptions import ModelQuotaExceededError

    cli.main(["budget", "init"])
    plan = scripted_team(monkeypatch, project).left["solo"][0]
    lock(project)
    record = [*RUN, "--record", "--arms", "solo", "--repeats", "3"]
    scripted_team(monkeypatch, project, solo=[plan, ModelQuotaExceededError("m", "the plan is used up"), plan])
    assert cli.main(record) == 1
    assert "same command" in capsys.readouterr().err
    runs = project / "recorded" / "scenarios" / "solo" / "m" / "s3"
    statuses = [json.loads((r / "result.json").read_text("utf-8"))["status"] for r in sorted(runs.iterdir())]
    assert statuses == ["feasible", "interrupted"]  # and the third one never started
    script = scripted_team(monkeypatch, project, copies=2)
    assert cli.main(record) == 0
    assert len(script.seen["solo"]) == 2 and len(list(runs.iterdir())) == 4  # an interrupted run stays, and is not counted
    assert cli.main(record) == 0 and len(list(runs.iterdir())) == 4


def test_a_run_that_was_lost_is_reported_and_counted_and_the_next_one_still_goes(project, monkeypatch, capsys):
    from pydantic_ai.exceptions import ModelServerError

    plan = scripted_team(monkeypatch, project).left["solo"][0]
    lost = ModelServerError("m", "empty answer")
    cli.main(["budget", "init"])
    lock(project)
    record = [*RUN, "--record", "--arms", "solo", "--repeats", "2"]
    script = scripted_team(monkeypatch, project, solo=[lost, lost, plan])
    assert cli.main(record) == 1
    assert capsys.readouterr().out.count("failed, ") == 1 and not script.left["solo"]
    assert cli.main(record) == 0  # a failure is a result, so nothing is left to run


def test_a_command_can_be_given_a_limit_of_its_own(project, monkeypatch, capsys):
    ledger = BudgetLedger.create(project / "ledger.jsonl", cap=10 * USD, alert=3 * USD)
    ledger.settle(ledger.reserve(USD, run_id="r", model="m"), USD, usage={})
    assert cli._open_ledger(0.5).cap == USD + USD // 2
    assert cli._open_ledger(50).cap == 10 * USD
    assert cli._open_ledger().cap == 10 * USD and cli._open_ledger().alert == 3 * USD


def test_run_without_scenarios_means_all_of_them(monkeypatch):
    assert cli.all_scenarios(cli.PACKAGE / "scenarios") == ["s1", "s2", "s3", "s4"]


def test_run_without_a_key_says_so_in_one_line(project, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(batch, "EVERYDAY", tmp_path / "everyday")
    monkeypatch.setattr(batch, "SLOTS", tmp_path / "slots")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    cli.main(["budget", "init"])
    code = cli.main(["run", "--billing", "api", "--model", "claude-haiku-5-5", "--scenarios", "s2"])
    assert code == 1
    assert capsys.readouterr().err.strip() == "`billing=api` needs ANTHROPIC_API_KEY in the environment."
    assert not (tmp_path / "everyday").exists()  # nothing was started


def test_new_scenarios_from_another_folder_are_a_series_of_their_own(project, monkeypatch, capsys):
    import shutil

    from trip_quest.baseline import PACKAGE

    script = scripted_team(monkeypatch, project)
    monkeypatch.setattr(cli, "_check_protocol", lambda: None)
    cli.main(["budget", "init"])
    lock(project)
    folder = project / "new_scenarios"
    folder.mkdir()
    shutil.copy(PACKAGE / "scenarios" / "s3.json", folder / "n1.json")
    (folder / "answers.json").write_text("{}", "utf-8")
    command = "run --billing subscription --model m --arms single solo team --record --parallel 3 --max-cost 2.50"
    assert cli.main([*command.split(), "--folder", str(folder)]) == 0
    assert not script.unused
    for arm in ("single", "solo", "team"):
        assert (project / "recorded" / "new_scenarios" / arm / "m" / "n1" / "run-01" / "result.json").exists()
