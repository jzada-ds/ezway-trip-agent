"""A few places to run in, shared by every command on this computer."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from pathlib import Path

from trip_quest.ledger import _lock, _unlock


@contextlib.asynccontextmanager
async def slot(folder: Path, count: int, *, wait: float = 1.0) -> AsyncIterator[None]:
    """Waits for a free place. The lock belongs to the operating system, so a process that dies gives its place back."""
    folder.mkdir(parents=True, exist_ok=True)
    while True:
        for n in range(1, count + 1):
            handle = (folder / f"{n}.lock").open("a+b")
            try:
                _lock(handle.fileno())
            except OSError:
                handle.close()
                continue
            try:
                yield
            finally:
                _unlock(handle.fileno())
                handle.close()
            return
        await asyncio.sleep(wait)
