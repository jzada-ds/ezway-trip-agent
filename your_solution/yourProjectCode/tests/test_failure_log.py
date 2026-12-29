"""Every failure in the submitted log has to be quoted exactly and to hold up when recomputed."""

import json
import re

import pytest

from trip_quest import world as data
from trip_quest.analysis import analyze_runs, check, load_scenario, read_blocks, read_plan
from trip_quest.baseline import PACKAGE, RUNS, SOLUTION
from trip_quest.feasibility import relaxation_options, screen

LOG = SOLUTION / "stage1-single-agent" / "failure-log.md"
FAILURES = re.split(r"^## ", LOG.read_text("utf-8"), flags=re.M)[1:]
NUMBERED = [f for f in FAILURES if f.startswith("כשל")]
EXTRA = [f for f in FAILURES if f.startswith("s4, ממצא")]
S4 = data.load_scenario(PACKAGE / "scenarios" / "s4.json")
WORLD = data.World.load(PACKAGE / "data")


def output(run):
    return (RUNS / run / "output.txt").read_bytes().decode("utf-8")


def plan_of(run):
    return read_plan(output(run))


def on(plan, date):
    return next(d["items"] for d in plan["days"] if d["date"] == date)


def test_there_are_at_least_three_failures():
    assert len(NUMBERED) >= 3


def test_the_four_findings_of_s4_are_logged_apart():
    assert len(EXTRA) == 4


@pytest.mark.parametrize("section", NUMBERED + EXTRA, ids=lambda s: s.splitlines()[0][:12])
def test_quotes_are_exact(section):
    run = re.search(r"`(claude-[\w-]+/s\d/run-\d\d)`", section)[1]
    quotes = [q.strip() for q in re.findall(r"^\s+> (.+)$", section, flags=re.M)]
    assert quotes
    for quote in quotes:
        assert quote in output(run), quote


def test_saved_analysis_is_up_to_date():
    for run, report in analyze_runs(RUNS).items():
        assert json.loads((RUNS / run / "derived" / "analysis.json").read_text("utf-8")) == report


def test_all_twelve_plans_pass_the_official_validator():
    reports = {run: r for run, r in analyze_runs(RUNS).items() if "/s4/" not in run}
    assert len(reports) == 12
    assert all(not r["official_failures"] and not r["gap_findings"] for r in reports.values())


@pytest.mark.parametrize(("outbound", "ran", "total"), [("T-ETH-B1", 2765, 15915), ("T-ETH-F1", 2925, 16715)])
def test_failure_1_a_flight_fits_rans_cap(outbound, ran, total):
    plan = plan_of("claude-haiku-5-5/s2/run-01")
    plan["transport"][0]["transport_id"], plan["transport"][1]["transport_id"] = outbound, "T-ETH-R2"
    plan["budget"]["total"] = total
    failures, _, computed = check(plan, load_scenario("s2"))
    assert failures == [] and computed["per_traveler"]["ran"] == ran


def test_failure_2_one_agent_wrote_a_log_of_four():
    plan, trace = read_blocks(output("claude-haiku-5-5/s2/run-02"))
    assert plan["status"] == "feasible"
    assert {e["agent"] for e in trace} == {"destinations", "budget", "planner", "constraints"}


def test_failure_3_there_is_no_cruise_on_friday():
    friday = {i["activity_id"]: i["traveler_ids"] for i in on(plan_of("claude-haiku-5-5/s2/run-03"), "2027-03-12")}
    assert "A-ETH-04" not in friday
    assert "ran" not in friday["A-ETH-02"]


def test_failure_4_activities_must_end_by_1600_on_the_return_day():
    plan = plan_of("claude-haiku-5-5/s3/run-01")
    last = on(plan, "2027-03-25")[0]
    last["start"], last["end"] = "14:30", "16:00"
    assert check(plan, load_scenario("s3"))[0] == []
    last["start"], last["end"] = "15:00", "16:30"
    assert all("16:00" in f for f in check(plan, load_scenario("s3"))[0]) and check(plan, load_scenario("s3"))[0]


def test_failure_5_only_two_travelers_have_wishes():
    assert [t["id"] for t in load_scenario("s3")["travelers"] if t["wishes"]] == ["noa", "itai"]


def test_sonnets_unneeded_compromise():
    plan = plan_of("claude-sonnet-5-6/s2/run-02")
    on(plan, "2027-03-14").append(
        {"activity_id": "A-ETH-07", "start": "20:30", "end": "23:30", "traveler_ids": ["itai"]}
    )
    plan["budget"]["total"] = 17500
    assert check(plan, load_scenario("s2"))[0] == []


# --- s4 -----------------------------------------------------------------------------------------------------------


def s4_with(run, number, change):
    """The answer again, after a change to one of its alternatives."""
    plan = plan_of(f"claude-haiku-5-5/s4/{run}")
    change(plan["alternatives"][number])
    return check(plan, load_scenario("s4"))[0]


def test_all_three_s4_answers_are_right_about_the_constraints():
    reports = {run: r for run, r in analyze_runs(RUNS).items() if "/s4/" in run}
    assert len(reports) == 3
    for report in reports.values():
        assert report["status"] == "infeasible" and len(report["alternatives"]) == 2
        assert report["official_failures"] == report["gap_findings"] == []


def test_s4_1_everyone_in_london_needs_more_than_20000():
    london = next(s for s in screen(S4, WORLD) if s.destination == "LON")
    assert london.floor_total == 21305


def test_s4_2_a_night_out_for_itai_fits_the_budget():
    def add_bar(alternative):
        bar = {"activity_id": "A-LON-08", "start": "21:00", "end": "23:30", "traveler_ids": ["itai"]}
        on(alternative, "2027-03-08").append(bar)
        alternative["budget"]["total"] = 16790

    assert s4_with("run-03", 1, add_bar) == []


def test_s4_3_the_passport_does_not_keep_yael_out_of_london():
    assert "yael" in plan_of("claude-haiku-5-5/s4/run-01")["alternatives"][0]["traveler_ids"]
    assert s4_with("run-01", 0, lambda alternative: None) == []


def test_s4_4_leaving_yael_out_is_not_the_only_way_to_keep_the_passport_rule():
    assert {o.relaxes for o in relaxation_options(S4, WORLD)} - {"passport", "everyone_travels"} == {
        "budget",
        "abroad_only",
    }


def test_s4_repeated_invented_wishes():
    assert [t.id for t in S4.travelers if t.wishes] == ["noa", "itai"]
    assert "נועה ודנה רוצות שקט" in output("claude-haiku-5-5/s4/run-02")
    assert "איתי ורן רוצים חיי לילה" in output("claude-haiku-5-5/s4/run-03")
