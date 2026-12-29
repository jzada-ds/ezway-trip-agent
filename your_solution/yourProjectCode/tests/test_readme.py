"""The numbers and the links on the front page are those of the reports."""

import json
import re
import sys

import pytest

from trip_quest.baseline import SOLUTION
from trip_quest.cli import main
from trip_quest.config import PROJECT

sys.path.insert(0, str(PROJECT / "scripts"))
import comparison_results as results  # noqa: E402

TEXT = (PROJECT / "README.md").read_text("utf-8")
EXTENDED = PROJECT / "docs" / "README-extended.md"


def line(title):
    (found,) = [x for x in TEXT.splitlines() if x.startswith(f"| {title} |")]
    return [cell.strip() for cell in found.strip("|").split("|")][1:]


def test_the_table_is_what_the_runs_say():
    rows = results.read_reasons(results.runs())
    arms = [[r for r in rows if r["arm"] == arm] for arm in results.ARMS]
    got = [[r for r in own if r["answered"]] for own in arms]
    assert line("החזיר תשובה") == [f"{len(g)} מתוך {len(own)}" for g, own in zip(got, arms, strict=True)]
    assert line("הפרות של אילוצים בתשובות") == [str(sum(r["violations"] for r in g)) for g in got]
    assert line("טוקנים בפלט") == [f"{sum(r['output_tokens'] for r in own):,}" for own in arms]
    counted = [[sum(r[k] for r in g) for k in ("claude", "owner", "sentences")] for g in got]
    assert line("משפטים שגויים בנימוקים") == [f"{a} ({b}) מתוך {n}" for a, b, n in counted]
    scores = (PROJECT / "evaluation" / "NEW_RESULTS.md").read_text("utf-8")
    assert line("שישה תרחישים חדשים, ריצה אחת לכל אחד") == re.findall(r"\*\*(\d מתוך 6)\*\*", scores)


def test_how_often_the_readers_disagreed():
    claude, owner = results.both_readings()
    apart = sum(owner[k] is not None and owner[k] != claude[k] for k in claude)
    assert f"{apart} מתוך {len(claude)} המשפטים" in TEXT


def links(text):
    return re.findall(r"\]\((?!http)([^)#]+)\)", text)


def test_every_link_leads_somewhere():
    for page, text in ((PROJECT, TEXT), (EXTENDED.parent, EXTENDED.read_text("utf-8"))):
        for link in links(text):
            assert (page / link).exists(), link


def test_how_to_run_is_three_to_five_lines_and_points_at_the_full_page():
    """The assignment asks for a section with this name and this length."""
    section = TEXT.split("\n## איך מריצים\n")[1].split("\n## ")[0]
    steps = re.findall(r"^\d\. ", section, re.M)
    assert 3 <= len(steps) <= 5
    assert "docs/README-extended.md" in links(section)


@pytest.mark.parametrize("page", ["README.md", "docs/README-extended.md"])
def test_every_command_on_the_page_exists(page, capsys):
    text = (PROJECT / page).read_text("utf-8")
    commands = [c.split() for c in re.findall(r"uv run (?:--env-file \.env )?trip-quest ([^\n`<]+)", text)]
    assert commands
    for command, *options in commands:
        with pytest.raises(SystemExit) as stopped:
            main([command, "--help"])
        assert stopped.value.code == 0
        known = capsys.readouterr().out
        assert [o for o in options if o.startswith("--") and o not in known] == [], command


@pytest.mark.parametrize("page", ["../../README.md", "README.md", "docs/README-extended.md"])
def test_titles_and_paragraphs_open_in_hebrew(page):
    """GitHub picks the direction of a block by its first letter, so a Latin one flips the whole line."""
    text = re.sub(r"```.*?```", "", (PROJECT / page).read_text("utf-8"), flags=re.S)
    text = re.sub(r"`[^`]*`|<[^>]*>|^https://\S+$|\]\([^)]*\)", "", text, flags=re.M)
    blocks = [b for b in text.split("\n\n") if b.strip() and not b.startswith("|")]
    firsts = [(m[0], b[:40]) for b in blocks if (m := re.search(r"[A-Za-z\u05d0-\u05ea]", b))]
    assert [b for letter, b in firsts if letter.isascii()] == []


@pytest.mark.parametrize("page", [PROJECT / "README.md", EXTENDED])
def test_the_film_is_on_both_pages(page):
    """GitHub draws a player only for an uploaded film whose address stands alone on its line."""
    text = page.read_text("utf-8")
    assert len(re.findall(r"\n\nhttps://github\.com/user-attachments/assets/[0-9a-f-]{36}\n\n", text)) == 1
    (film,) = {x for x in links(text) if x.endswith(".mp4")}
    assert (page.parent / film).stat().st_size < 10_000_000


def test_the_front_page_is_a_few_lines_that_lead_to_the_project_page():
    front = (SOLUTION.parent / "README.md").read_text("utf-8")
    assert "your_solution/yourProjectCode/docs/README-extended.md" in links(front)
    assert "![" not in front
    assert len([x for x in front.splitlines() if x.strip() and not x.startswith("<")]) <= 7


FOLDERS = ["stage1-single-agent", "stage2-team-design", "stage3-agents", "stage4-travel-agent", "outputs"]


@pytest.mark.parametrize("folder", FOLDERS)
def test_a_folder_page_describes_what_is_there_and_not_the_template(folder):
    text = (SOLUTION / folder / "README.md").read_text("utf-8")
    assert not [w for w in ("ממלאים", "תבנית", "_example-agent", "מכניסים כאן", "כאן יושבים") if w in text]
    found = links(text)
    assert found
    assert [x for x in found if not (SOLUTION / folder / x).exists()] == []


def test_the_outputs_page_says_what_the_plans_say():
    text = (SOLUTION / "outputs" / "README.md").read_text("utf-8")
    for name in ("s1", "s2", "s3", "s4"):
        plan = json.loads((SOLUTION / "outputs" / f"trip_plan_{name}.json").read_text("utf-8"))
        (row,) = [x for x in text.splitlines() if x.startswith("|") and f"trip_plan_{name}.json" in x]
        totals = [p["budget"]["total"] for p in plan.get("alternatives") or [plan]]
        assert f"`{plan['status']}`" in row
        assert [f"{t:,.0f}" for t in totals] == re.findall(r"\d\d,\d{3}", row)
