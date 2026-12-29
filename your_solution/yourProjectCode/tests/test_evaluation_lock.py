import hashlib
import json
import re
import sys

import pytest

from trip_quest.config import PROJECT

EVALUATION = PROJECT / "evaluation"
sys.path.insert(0, str(PROJECT / "scripts"))


@pytest.mark.parametrize(("lock", "files"), [("LOCK.sha256", 14), ("LOCK_2.sha256", 13), ("LOCK_3.sha256", 2)])
def test_nothing_that_decides_a_measurement_has_changed(lock, files):
    """A failure here means the rules moved after results were seen. Record it in DEVIATIONS.md and measure again."""
    lines = (EVALUATION / lock).read_text("utf-8").splitlines()
    assert len(lines) == files
    for line in lines:
        expected, name = line.split("  ")
        found = hashlib.sha256((PROJECT / name).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
        assert found == expected, name


def test_the_new_scenarios_come_from_the_locked_script():
    import new_scenarios

    for name, value in new_scenarios.build().items():
        assert (EVALUATION / "new_scenarios" / name).read_bytes().replace(b"\r\n", b"\n") == new_scenarios.as_bytes(value)
    truth = json.loads((EVALUATION / "new_scenarios" / "answers.json").read_text("utf-8"))
    assert sum(bool(t["possible"]) for t in truth.values()) == 3
    assert all(t["possible"] or len(t["ways_out"]) >= 2 for t in truth.values())


def test_the_labelling_sheet_is_reproducible_and_gives_nothing_away():
    import label_sheet

    items = label_sheet.build()
    sheet = (EVALUATION / "human_labels" / "sheet.html").read_text("utf-8")
    assert sheet == label_sheet.page(items)
    assert len(items) == 64 and [i["id"] for i in items] == list(range(1, 65))
    data = json.loads(re.search(r"const items = (.*);\n", sheet)[1])
    assert all(set(item) <= {"id", "kind", "text", "near", "facts"} for item in data)
