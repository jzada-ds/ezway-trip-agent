"""The published tables are the ones the scripts make from the saved runs."""

import sys

from trip_quest.config import PROJECT

sys.path.insert(0, str(PROJECT / "scripts"))
import new_report  # noqa: E402


def test_the_report_on_the_new_scenarios_shows_what_the_script_counts():
    text = new_report.DOCUMENT.read_text("utf-8")
    assert new_report.filled(text, new_report.tables()) == text
