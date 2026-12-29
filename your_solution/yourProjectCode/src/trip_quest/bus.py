"""The only way agents reach each other. The trace is read off the messages that passed here, so nobody writes it."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

HUB = "travel_agent"
AGENTS = (HUB, "planner", "auditor")
ORGANIZER = "organizer"
MAX_ROUNDS = 3
"""The first proposal is round 1."""
_MAY = {
    HUB: {"propose", "revise", "approve", "escalate"},
    "planner": {"propose", "revise"},
    "auditor": {"approve", "veto"},
}


class NotAllowed(ValueError):
    """A message that the rules of the team don't permit. It is a bug in the flow, never an agent's mistake."""


@dataclass(frozen=True)
class Message:
    step: int
    sender: str
    to: str
    action: str
    summary: str
    round: int
    body: dict[str, Any] = field(default_factory=dict)
    at: str = ""


class MessageBus:
    def __init__(self, log: Path) -> None:
        self.messages: list[Message] = []
        self._log = log
        log.touch(exist_ok=False)

    def send(
        self, sender: str, to: str, action: str, summary: str, *, round: int, body: dict[str, Any] | None = None
    ) -> Message:
        summary = " ".join(summary.split())
        if sender == HUB:
            allowed = to in ("planner", "auditor", ORGANIZER)
        else:
            allowed = sender in AGENTS and to == HUB
        if not allowed:
            raise NotAllowed(f"{sender} can't write to {to}")
        if action not in _MAY[sender]:
            raise NotAllowed(f"{sender} can't {action}")
        if not 1 <= round <= MAX_ROUNDS:
            raise NotAllowed(f"round {round}")
        if not summary:
            raise NotAllowed("an empty summary")
        at = datetime.now(UTC).isoformat()
        message = Message(len(self.messages) + 1, sender, to, action, summary, round, body or {}, at)
        with self._log.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(asdict(message), ensure_ascii=False) + "\n")
        self.messages.append(message)
        return message

    def trace(self) -> list[dict[str, Any]]:
        """The official format: these five fields and nothing else."""
        return [
            {"step": m.step, "agent": m.sender, "action": m.action, "summary": m.summary, "round": m.round}
            for m in self.messages
        ]
