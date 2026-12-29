"""The stage 4 files have to say what the code does."""

import re

import pytest

from trip_quest.baseline import SOLUTION
from trip_quest.bus import MAX_ROUNDS
from trip_quest.travel_agent import PROMPT

FOLDER = SOLUTION / "stage4-travel-agent"
SECTIONS = {
    "travel-agent.md": [
        "## תפקיד",
        "## הוראות (הפרומפט המלא)",
        "## סדר עבודה ותלויות",
        "## איך הוא מנהל פסילות",
        "## איך הסוכנים מדברים",
        "## מה למדתי",
    ],
    "rules.md": ["## מגבלת סבבים", "## מתי התוכנית מוכנה", "## מתי עוצרים ופונים לנועה", "## מה הוא לא עושה"],
    "flow.md": ["```mermaid"],
}


@pytest.mark.parametrize("name", SECTIONS)
def test_every_section_is_there_and_no_template_text(name):
    text = (FOLDER / name).read_text("utf-8")
    assert [s for s in SECTIONS[name] if s not in text] == []
    assert "תבנית. מחליפים" not in text


def test_the_document_holds_the_prompt_that_runs():
    assert PROMPT.read_text("utf-8").strip() in (FOLDER / "travel-agent.md").read_text("utf-8")


def test_the_round_limit_in_the_rules_is_the_one_in_the_code():
    assert MAX_ROUNDS == 3
    assert "**3 סבבים, כולל ההצעה הראשונה**" in (FOLDER / "rules.md").read_text("utf-8")


DIAGRAMS = [SOLUTION / "stage2-team-design" / "team-diagram.md", SOLUTION / "stage4-travel-agent" / "flow.md"]


@pytest.mark.parametrize("path", DIAGRAMS, ids=lambda p: p.name)
def test_no_label_holds_a_bare_quote_which_breaks_the_whole_diagram(path):
    blocks = re.findall(r"```mermaid\n(.*?)```", path.read_text("utf-8"), re.S)
    assert blocks
    for label in re.findall(r"[\[{|]([^\[\]{}|\n]*)[\]}|]", "\n".join(blocks)):
        inside = label.strip('()')
        if inside.startswith('"') and inside.endswith('"'):
            inside = inside[1:-1]
        assert '"' not in inside, label
