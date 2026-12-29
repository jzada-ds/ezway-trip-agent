import json
import shutil

import pytest

from trip_quest.baseline import RUNS
from trip_quest.measure import (
    TEAM_RUNS,
    arms_texts,
    baseline_texts,
    build_sheet,
    comparison_texts,
    planner_texts,
    read_rulings,
    shuffled,
    summary,
    team_texts,
)


def test_every_haiku_run_of_the_single_agent_is_measured():
    texts = baseline_texts("claude-haiku-5-5")
    assert [t.name for t in texts] == [f"{s}/run-0{n}" for s in ("s2", "s3", "s4") for n in (1, 2, 3)]
    assert all(t.material.sentences and "P1.cost" in t.material.facts for t in texts)
    assert "P2.cost" in texts[-1].material.facts


def test_the_order_is_mixed_and_the_label_says_nothing():
    texts = baseline_texts("claude-haiku-5-5")
    mixed = shuffled(texts, seed="x")
    assert sorted(t.name for t in mixed.values()) == [t.name for t in texts]
    assert [t.name for t in mixed.values()] != [t.name for t in texts]
    assert list(mixed) == [f"text-{n:02d}" for n in range(1, 10)]


def verdicts(texts, **false):
    """Every sentence true, except the named ones: {label: {n: why}}."""
    return {
        label: [
            {"n": s.n, "facts": ["trip"], "why": false.get(label, {}).get(s.n, ""), "verdict": "false" if s.n in false.get(label, {}) else "true"}
            for s in t.material.sentences
        ]
        for label, t in texts.items()
    }


def test_the_sheet_shows_suspects_with_their_facts_and_no_run_name():
    texts = shuffled(baseline_texts("claude-haiku-5-5"), seed="x")
    passes = [verdicts(texts, **{"text-01": {2: "לא"}}), verdicts(texts, **{"text-01": {2: "גם לא"}, "text-03": {1: "שגוי"}})]
    sheet = build_sheet(texts, passes)
    assert [(x["text"], x["n"]) for x in sheet] == [("text-01", 2), ("text-03", 1)]
    assert sheet[0]["judges"] == ["לא", "גם לא"] and sheet[0]["facts"]["trip"]
    assert not any(t.name in json.dumps(sheet, ensure_ascii=False) for t in texts.values())


def test_every_suspect_needs_a_ruling(tmp_path):
    sheet = [{"text": "text-01", "n": 2}, {"text": "text-03", "n": 1}]
    path = tmp_path / "rulings.json"
    path.write_text(json.dumps([{"text": "text-01", "n": 2, "false": True, "why": "סכום"}]), "utf-8")
    with pytest.raises(ValueError, match="text-03"):
        read_rulings(path, sheet)


def test_the_summary_counts_only_confirmed_statements():
    texts = shuffled(baseline_texts("claude-haiku-5-5"), seed="x")
    passes = [verdicts(texts, **{"text-01": {2: "לא", 3: "לא"}}), verdicts(texts)]
    rows = summary(texts, passes, {("text-01", 2): True, ("text-01", 3): False})
    row = next(r for r in rows if r["run"] == texts["text-01"].name)
    assert (row["suspected"], row["false"]) == (2, 1)
    assert sum(r["false"] for r in rows) == 1
    assert [r["run"] for r in rows] == sorted(r["run"] for r in rows)
    assert {"model_seconds", "output_tokens", "wishes", "plans"} <= set(row)


def test_measuring_reads_the_original_answers_and_never_writes_there():
    before = {p: p.stat().st_mtime_ns for p in RUNS.rglob("*") if p.is_file()}
    baseline_texts("claude-haiku-5-5")
    assert before == {p: p.stat().st_mtime_ns for p in RUNS.rglob("*") if p.is_file()}


def test_the_planners_final_reasons_are_measured_like_the_single_agents(tmp_path):
    """Exam runs only, the last proposal only, and the tokens of all its rounds."""
    plan = {
        "scenario_id": "s2",
        "status": "feasible",
        "destination": "ETH",
        "traveler_ids": ["noa"],
        "transport": [{"date": "2027-03-11", "transport_id": "T-ETH-F1", "traveler_ids": ["noa"]}],
        "documents": [],
        "lodging": [],
        "days": [],
        "budget": {"total": 280},
        "tradeoffs": [{"issue": "טיסה", "decision": "טיסת בוקר.", "reason": "זולה. מוקדמת."}],
    }
    used = {"requests": 2, "input_tokens": 10, "output_tokens": 5, "thinking_tokens": 3, "model_seconds": 1.5}
    for test in ("practice-1", "s2"):
        run = tmp_path / test / "run-01"
        for name in ("round-1", "round-2", "derived"):
            (run / name).mkdir(parents=True)
            (run / name / "usage.json").write_text(json.dumps(used), "utf-8")
        (run / "round-1" / "request.json").write_text('{"model": "some-model"}', "utf-8")
        (run / "derived" / "plan.json").write_text(json.dumps(plan, ensure_ascii=False), "utf-8")
    (tmp_path / "s2" / "run-02" / "round-1").mkdir(parents=True)

    (text,) = planner_texts("some-model", tmp_path)
    assert text.name == "s2/run-01"
    assert [s.text for s in text.material.sentences] == ["טיסה", "טיסת בוקר.", "זולה.", "מוקדמת."]
    assert "P1.cost" in text.material.facts
    assert text.usage == {"requests": 4, "input_tokens": 20, "output_tokens": 10, "thinking_tokens": 6, "model_seconds": 3.0}
    assert planner_texts("another-model", tmp_path) == []


# --- the whole team against the single agent -----------------------------------------------------------------------


def team_run(root, name, plan, usage):
    folder = root / "some-model" / name / "run-01"
    folder.mkdir(parents=True)
    if plan is not None:
        (folder / "trip_plan.json").write_text(json.dumps(plan, ensure_ascii=False), "utf-8")
    result = {"status": plan["status"] if plan else "unresolved", "usage": usage}
    (folder / "result.json").write_text(json.dumps(result), "utf-8")


TRIP = {
    "scenario_id": "s2",
    "status": "feasible",
    "destination": "ETH",
    "traveler_ids": ["noa"],
    "transport": [{"date": "2027-03-11", "transport_id": "T-ETH-F1", "traveler_ids": ["noa"]}],
    "documents": [],
    "lodging": [],
    "days": [],
    "budget": {"total": 280},
    "tradeoffs": [{"issue": "טיסה", "decision": "טיסת בוקר.", "reason": "זולה."}],
}
TOOK = {"requests": 5, "input_tokens": 9, "output_tokens": 8, "thinking_tokens": 7, "model_seconds": 1.5, "wall_seconds": 2.0}


def test_only_what_an_agent_of_the_team_wrote_is_judged(tmp_path):
    """The first tradeoff of an alternative and the blocking constraints come from a template in the code."""
    given_up = {"issue": "האילוץ שמוותרים עליו", "decision": "מתבנית.", "reason": "גם מתבנית."}
    alternative = {k: v for k, v in TRIP.items() if k not in ("scenario_id", "status")} | {"relaxes": ["abroad_only"]}
    alternative["tradeoffs"] = [given_up, *TRIP["tradeoffs"]]
    stuck = {
        "scenario_id": "s4",
        "status": "infeasible",
        "violated_constraints": ["מתבנית"],
        "question_for_human": "על מה מוותרים?",
        "alternatives": [alternative, alternative],
    }
    team_run(tmp_path, "s2", TRIP, TOOK)
    team_run(tmp_path, "s3", None, TOOK)
    team_run(tmp_path, "s4", stuck, TOOK)
    trip, choice = team_texts("some-model", tmp_path)
    assert [t.name for t in (trip, choice)] == ["s2/run-01", "s4/run-01"]
    assert [s.text for s in trip.material.sentences] == ["טיסה", "טיסת בוקר.", "זולה."]
    assert [s.text for s in choice.material.sentences] == ["על מה מוותרים?", *["טיסה", "טיסת בוקר.", "זולה."] * 2]
    assert [s.n for s in choice.material.sentences] == list(range(1, 8))
    assert len(choice.plans) == 2 and len(choice.plans[0].tradeoffs) == 2
    assert trip.usage == {k: v for k, v in TOOK.items() if k != "wall_seconds"}


def test_both_sides_are_compared_on_the_same_kind_of_text(tmp_path):
    team_run(tmp_path, "s2", TRIP, TOOK)
    texts = comparison_texts("claude-haiku-5-5", tmp_path / "nothing-here")
    assert [t.name for t in texts][:2] == ["single-agent/s2/run-01", "single-agent/s2/run-02"] and len(texts) == 9
    places = {s.place for t in texts for s in t.material.sentences}
    assert places and all("פשרה" in p or p == "שאלה לנועה" for p in places)
    whole = {t.name: t for t in baseline_texts("claude-haiku-5-5")}
    for t in texts:
        full = whole[t.name.removeprefix("single-agent/")]
        assert t.usage == full.usage and t.material.facts == full.material.facts
        assert [s.n for s in t.material.sentences] == list(range(1, len(t.material.sentences) + 1))


def test_three_architectures_are_read_in_one_batch_and_only_what_they_share(tmp_path):
    texts = arms_texts("claude-haiku-5-5", tmp_path / "nothing-here")
    assert {t.name.split("/")[0] for t in texts} == {"single"} and len(texts) == 9
    recorded = tmp_path / "scenarios"
    source = TEAM_RUNS / "claude-haiku-5-5" / "s2" / "run-01"
    for arm in ("solo", "team"):
        shutil.copytree(source, recorded / arm / "claude-haiku-5-5" / "s2" / "run-01", ignore=shutil.ignore_patterns("calls"))
    texts = arms_texts("claude-haiku-5-5", recorded)
    assert [t.name for t in texts if not t.name.startswith("single")] == ["solo/s2/run-01", "team/s2/run-01"]
    assert all("פשרה" in s.place or s.place == "שאלה לנועה" for t in texts for s in t.material.sentences)
