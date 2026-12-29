"""More runs at once than the locked code allows, without changing the locked code."""

import os
import subprocess
import sys

from trip_quest.config import PROJECT

SHOW = """
import runpy, sys
from trip_quest import batch, cli
async def show(self, jobs, parallel): print(len(jobs), parallel, batch.MOST_AT_ONCE)
batch.Batch.run = show
cli._open_ledger = lambda most: None
sys.argv = ["wide.py", *sys.argv[1:]]
runpy.run_path("scripts/wide.py", run_name="__main__")
"""


def wide(*args):
    env = os.environ | {"PYTHONUTF8": "1"}
    return subprocess.run([sys.executable, "-c", SHOW, *args], cwd=PROJECT, env=env, capture_output=True, text=True)


def test_the_same_command_with_more_places():
    run = "run --billing subscription --model m --arms solo team --scenarios s2 s3 --parallel 6"
    done = wide(*run.split())
    assert done.stdout.split() == ["4", "6", "10"], done.stderr


def test_there_is_still_a_limit():
    done = wide(*"run --billing subscription --model m --parallel 11".split())
    assert done.returncode and "10" in done.stderr


def test_only_the_script_has_more_places():
    """What each recorded run was made with is checked call by call in test_comparison_runs."""
    from trip_quest import batch

    assert batch.MOST_AT_ONCE == 3
