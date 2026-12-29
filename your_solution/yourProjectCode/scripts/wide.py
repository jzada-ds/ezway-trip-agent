"""The same commands as `trip-quest`, with up to 10 runs at once instead of 3.

    uv run python scripts/wide.py run --billing api --model claude-haiku-5-5 ... --parallel 6

The limit is part of the locked code, and the user raised it after the lock. Only the timetable changes here: prompts,
checks, models, budget and what is saved are the same. See evaluation/DEVIATIONS.md, section 5.
"""

from __future__ import annotations

import argparse
import sys

from trip_quest import batch, cli

MOST = 10
"""Over all the commands that run on this computer together."""
_add = argparse.ArgumentParser.add_argument


def _wider(self: argparse.ArgumentParser, *names: str, **options: object) -> argparse.Action:
    if "--parallel" in names:
        options |= {"choices": range(1, MOST + 1)}
    return _add(self, *names, **options)


if __name__ == "__main__":
    batch.MOST_AT_ONCE = MOST
    argparse.ArgumentParser.add_argument = _wider
    sys.exit(cli.main())
