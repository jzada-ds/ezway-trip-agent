import json

import pytest

from trip_quest.analysis import official
from trip_quest.bus import AGENTS, HUB, MessageBus, NotAllowed


@pytest.fixture
def bus(tmp_path):
    return MessageBus(tmp_path / "messages.jsonl")


def test_every_message_becomes_one_line_of_the_trace_in_order(bus):
    bus.send(HUB, "auditor", "propose", "שלושה יעדים", round=1)
    bus.send("auditor", HUB, "veto", "יעד אחד נפסל", round=1, body={"evidence": ["דרכון"]})
    bus.send(HUB, "planner", "revise", "לתקן", round=2)
    assert bus.trace() == [
        {"step": 1, "agent": HUB, "action": "propose", "summary": "שלושה יעדים", "round": 1},
        {"step": 2, "agent": "auditor", "action": "veto", "summary": "יעד אחד נפסל", "round": 1},
        {"step": 3, "agent": HUB, "action": "revise", "summary": "לתקן", "round": 2},
    ]
    assert official().check_trace(bus.trace(), {}, "feasible") == ([], [])


def test_agents_can_not_talk_to_each_other(bus):
    for sender, to in [("planner", "auditor"), ("auditor", "planner"), ("planner", "organizer"), (HUB, HUB)]:
        with pytest.raises(NotAllowed):
            bus.send(sender, to, "propose", "שלום", round=1)
    assert bus.trace() == []


@pytest.mark.parametrize(
    ("sender", "action", "round", "summary"),
    [
        ("planner", "veto", 1, "לא"),  # only the auditor may veto
        (HUB, "veto", 1, "לא"),
        ("planner", "approve", 1, "כן"),
        ("auditor", "propose", 1, "הצעה"),
        ("auditor", "escalate", 1, "לנועה"),
        (HUB, "propose", 0, "מוקדם"),
        (HUB, "propose", 4, "סבב רביעי"),
        (HUB, "propose", 1, "  "),
        (HUB, "shout", 1, "פעולה שלא קיימת"),
    ],
)
def test_a_message_outside_an_agents_role_is_refused(bus, sender, action, round, summary):
    with pytest.raises(NotAllowed):
        bus.send(sender, "planner" if sender == HUB else HUB, action, summary, round=round)


def test_a_message_is_on_disk_before_anyone_acts_on_it(bus, tmp_path):
    bus.send("planner", HUB, "propose", "תוכנית", round=1, body={"plan": {"destination": "X"}})
    line = json.loads((tmp_path / "messages.jsonl").read_text("utf-8"))
    assert line["sender"] == "planner" and line["to"] == HUB and line["body"] == {"plan": {"destination": "X"}}
    assert line["step"] == 1 and line["at"]


def test_a_log_is_never_written_over(tmp_path):
    (tmp_path / "messages.jsonl").write_text("old", "utf-8")
    with pytest.raises(FileExistsError):
        MessageBus(tmp_path / "messages.jsonl")


def test_a_long_summary_is_one_line(bus):
    bus.send(HUB, "planner", "propose", "שורה\nועוד שורה", round=1)
    assert bus.trace()[0]["summary"] == "שורה ועוד שורה"


def test_the_team_has_three_agents():
    assert AGENTS == (HUB, "planner", "auditor")
