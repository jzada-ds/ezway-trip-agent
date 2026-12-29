import asyncio
import json

import pytest
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

from trip_quest import stage3
from trip_quest.cases import labels, load_case
from trip_quest.baseline import RUNS
from trip_quest.cli import BASELINE_MAX_TOKENS
from trip_quest.stage3 import (
    PromptNotLocked,
    planner_task,
    require_locked_prompt,
    run_auditor_case,
    score_auditor,
    settings_for,
)


def test_the_exam_can_not_start_before_the_prompt_is_locked(tmp_path, monkeypatch):
    monkeypatch.setattr(stage3, "AGENT_LOCK", tmp_path / "missing")
    require_locked_prompt("auditor", "practice-1")
    with pytest.raises(PromptNotLocked):
        require_locked_prompt("auditor", "test-1")
    (tmp_path / "missing").write_text(f"{stage3.prompt_sha256('auditor')}  auditor\n", "utf-8")
    require_locked_prompt("auditor", "test-1")
    (tmp_path / "missing").write_text(f"{'0' * 64}  auditor\n", "utf-8")
    with pytest.raises(PromptNotLocked):
        require_locked_prompt("auditor", "test-1")


def test_planner_tasks_come_from_the_locked_file():
    changed = planner_task("changed")
    assert changed.scenario.group_budget_ils == 13500 and changed.world.activities["A-ETH-07"].price_pp == 150
    four = planner_task("s4-four")
    assert four.going == ("noa", "dana", "itai", "ran") and four.relaxes == ("everyone_travels",)


def review(task, *wrong):
    findings = [
        {
            "n": s.n,
            "fact_ids": ["trip"],
            "finding": "לא נכון" if s.n in wrong else "",
            "status": "contradicted" if s.n in wrong else "supported",
            "remedy": "reword" if s.n in wrong else "none",
        }
        for s in task.sentences
    ]
    return json.dumps({"findings": findings, "concerns": []}, ensure_ascii=False)


def test_an_auditor_run_is_saved_with_its_verdict_and_scored_per_tradeoff(tmp_path):
    task = stage3.auditor_task(load_case("practice-2"))
    # Tradeoff 1 is false and tradeoff 2 is true. Both get a veto here.
    wrong = [s.n for s in task.sentences if "פשרה 1," in s.place and "הסיבה" in s.place]
    wrong += [s.n for s in task.sentences if "פשרה 2," in s.place and "הסיבה" in s.place]
    model = FunctionModel(lambda m, i: ModelResponse(parts=[TextPart(review(task, *wrong))]))
    asyncio.run(run_auditor_case("practice-2", tmp_path, model=model, settings={"max_tokens": 9}, facts={}))
    verdict = json.loads((tmp_path / "derived" / "verdict.json").read_text("utf-8"))
    assert verdict["decision"] == "veto"
    score = score_auditor("practice-2", tmp_path, labels()["practice-2"])
    assert score["caught"] == [1] and score["missed"] == [4, 6] and score["wrongly_rejected"] == [2]
    assert score["other_vetoes"] == [] and score["requests"] == 1


def test_a_veto_on_a_wish_is_reported_on_its_own(tmp_path):
    task = stage3.auditor_task(load_case("practice-2"))
    wish = next(s.n for s in task.sentences if s.place.endswith("רצון"))
    model = FunctionModel(lambda m, i: ModelResponse(parts=[TextPart(review(task, wish))]))
    asyncio.run(run_auditor_case("practice-2", tmp_path, model=model, settings={"max_tokens": 9}, facts={}))
    assert score_auditor("practice-2", tmp_path, labels()["practice-2"])["other_vetoes"] == [wish]


def test_no_output_limit_decides_the_comparison():
    """The single agent never reached its limit. The planner did, inside the team, so its limit is higher."""
    answers = [p.read_text("utf-8") for p in (RUNS / "claude-haiku-5-5").glob("*/run-*/response_raw.json")]
    assert len(answers) == 9 and not any('"finish_reason": "length"' in a for a in answers)
    assert settings_for("planner")["max_tokens"] > BASELINE_MAX_TOKENS
    assert settings_for("planner")["anthropic_effort"] == settings_for("auditor")["anthropic_effort"]
    assert settings_for("auditor")["max_tokens"] == 16_000


def test_saved_proposals_can_be_judged_again_without_a_model_or_a_change_to_the_run():
    run = stage3.AGENT_RUNS / "planner" / "s2" / "run-03"
    before = {p: p.read_bytes() for p in run.rglob("*") if p.is_file()}
    again = stage3.recheck_planner("s2", run)
    # Round 1 was rejected because one more meal was priced at zero. See DEVIATIONS.md, entry 2.
    assert [r["round"] for r in again] == [1, 2, 3]
    assert again[0]["violations"] == [] and again[2]["violations"] == []
    assert {p: p.read_bytes() for p in run.rglob("*") if p.is_file()} == before
