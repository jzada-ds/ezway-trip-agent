"""Persistent spending ledger for paid API requests.

Every paid request reserves its worst-case cost on disk before it is sent. Spending is always recomputed from the
file, so it survives restarts, and anything uncertain (a crash, a timeout, a missing usage report) counts as spent.
Amounts are integers in nano-dollars, so no rounding can hide a cost.
"""

from __future__ import annotations

import contextlib
import json
import os
import time
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

USD = 1_000_000_000
"""One US dollar in the ledger's unit."""

_LOCK_TIMEOUT_SECONDS = 30


class LedgerError(RuntimeError):
    """Base class: any of these means the paid request must not be sent."""


class LedgerMissing(LedgerError):
    pass


class LedgerCorrupt(LedgerError):
    pass


class BudgetExceeded(LedgerError):
    pass


class AlertPause(LedgerError):
    """Spending reached the alert level and nobody has acknowledged it yet."""


@contextlib.contextmanager
def _exclusive(lock_path: Path) -> Iterator[None]:
    """Hold an operating-system lock, which is released even if the process dies."""
    with lock_path.open("a+b") as handle:
        deadline = time.monotonic() + _LOCK_TIMEOUT_SECONDS
        while True:
            try:
                _lock(handle.fileno())
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise LedgerError(f"Could not lock {lock_path}") from None
                time.sleep(0.02)
        try:
            yield
        finally:
            _unlock(handle.fileno())


if os.name == "nt":
    import msvcrt

    def _lock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

    def _unlock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _lock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)


class BudgetLedger:
    def __init__(self, path: Path, *, cap: int, alert: int) -> None:
        self.path = Path(path)
        self.cap = cap
        self.alert = alert

    @classmethod
    def create(cls, path: Path, *, cap: int, alert: int) -> BudgetLedger:
        """Start a new ledger. Refuses to replace an existing one, because that would forget past spending."""
        ledger = cls(path, cap=cap, alert=alert)
        ledger.path.parent.mkdir(parents=True, exist_ok=True)
        with ledger.path.open("x", encoding="utf-8"):
            pass
        ledger._append({"event": "open", "unit": "nano-usd"})
        return ledger

    @classmethod
    def open(cls, path: Path, *, cap: int, alert: int) -> BudgetLedger:
        ledger = cls(path, cap=cap, alert=alert)
        if not ledger.path.is_file():
            raise LedgerMissing(f"No spending ledger at {ledger.path}. Past spending is unknown, so nothing is sent.")
        return ledger

    def committed(self) -> int:
        """Settled costs plus every reservation that was never settled."""
        with self._locked():
            return self._read()[0]

    def reserve(self, amount: int, *, run_id: str, model: str) -> str:
        with self._locked():
            committed, _, acknowledged = self._read()
            if committed + amount > self.cap:
                raise BudgetExceeded(
                    f"Refused: ${committed / USD:.4f} committed plus a worst case of ${amount / USD:.4f} "
                    f"is above the ${self.cap / USD:.2f} cap."
                )
            if committed >= self.alert and not acknowledged:
                raise AlertPause(f"Spending reached ${committed / USD:.4f}, the alert level is ${self.alert / USD:.2f}.")
            reservation = uuid.uuid4().hex
            self._append(
                {"event": "reserve", "billing": "api", "id": reservation, "amount": amount, "run_id": run_id, "model": model}
            )
            return reservation

    def settle(self, reservation: str, cost: int, *, usage: dict[str, Any]) -> None:
        with self._locked():
            if reservation not in self._read()[1]:
                raise LedgerCorrupt(f"Reservation {reservation} is not open.")
            self._append({"event": "settle", "id": reservation, "cost": cost, "usage": usage})

    def fail(self, reservation: str, *, error: str) -> None:
        """Note a failure. The reservation stays committed, since a failed request may still have been billed."""
        with self._locked():
            self._append({"event": "fail", "id": reservation, "error": error})

    def acknowledge_alert(self) -> None:
        with self._locked():
            self._append({"event": "ack_alert"})

    def record_subscription(self, *, run_id: str, model: str, equivalent: int | None, usage: dict[str, Any]) -> None:
        """Log plan usage with its API-equivalent cost. It is not money spent, so it never counts as committed."""
        with self._locked():
            self._append(
                {
                    "event": "subscription",
                    "billing": "subscription",
                    "run_id": run_id,
                    "model": model,
                    "api_equivalent": equivalent,
                    "usage": usage,
                }
            )

    def _locked(self) -> contextlib.AbstractContextManager[None]:
        return _exclusive(self.path.with_suffix(".lock"))

    def _append(self, event: dict[str, Any]) -> None:
        line = json.dumps({**event, "at": datetime.now(UTC).isoformat()}, ensure_ascii=False) + "\n"
        with self.path.open("a", encoding="utf-8", newline="\n") as f:
            f.write(line)
            f.flush()
            os.fsync(f.fileno())

    def _read(self) -> tuple[int, dict[str, int], bool]:
        """Return (committed, open reservations, alert acknowledged)."""
        reserved: dict[str, int] = {}
        settled = 0
        acknowledged = False
        try:
            for line in self.path.read_text(encoding="utf-8").splitlines():
                event = json.loads(line)
                match event["event"]:
                    case "open" | "fail" | "subscription":
                        pass
                    case "reserve":
                        reserved[event["id"]] = int(event["amount"])
                    case "settle":
                        del reserved[event["id"]]
                        settled += int(event["cost"])
                    case "ack_alert":
                        acknowledged = True
                    case other:
                        raise ValueError(f"unknown event {other!r}")
        except (ValueError, KeyError, TypeError) as error:
            raise LedgerCorrupt(f"{self.path} is damaged ({error!r}). Past spending is unknown, so nothing is sent.") from error
        return settled + sum(reserved.values()), reserved, acknowledged
