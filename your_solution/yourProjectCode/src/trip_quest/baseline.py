"""Stage 1: one agent, one call, no tools, no correction loop.

The answer is written to disk exactly as it arrived, before any code reads it. Checks run later, as a separate step
that writes to a separate folder, so a bug there can't harm the evidence.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic_ai.direct import model_request
from pydantic_ai.messages import ModelMessagesTypeAdapter, ModelRequest, ModelResponse
from pydantic_ai.models import Model
from pydantic_ai.settings import ModelSettings

SOLUTION = Path(__file__).resolve().parents[3]
PACKAGE = SOLUTION.parent / "instructions_and_data"
TEMPLATE = Path(__file__).parent / "prompts" / "baseline.md"
RUNS = SOLUTION / "stage1-single-agent" / "runs"


def _scenario_field_notes() -> str:
    """The field table and the note on wishes, without the table that describes the other scenarios."""
    text = (PACKAGE / "scenarios" / "README.md").read_text("utf-8")
    return text[text.index("| שדה |") :]


def render_prompt(scenario: str, source: Path | None = None) -> str:
    """`source` is for a scenario that isn't part of the official package."""

    def fill(match: re.Match[str]) -> str:
        name = match[1]
        if name == "scenario" and source:
            return source.read_text("utf-8").strip()
        if name == "scenario":
            name = f"scenarios/{scenario}.json"
        elif name == "scenario-fields":
            return _scenario_field_notes().strip()
        return (PACKAGE / name).read_text("utf-8").strip()

    return re.sub(r"\{\{(.+?)\}\}", fill, TEMPLATE.read_text("utf-8"))


def allocate_run(root: Path, model: str, scenario: str) -> Path:
    """Create the next numbered folder. Numbers only go up, so a missing run stays visible."""
    parent = root / model / scenario
    parent.mkdir(parents=True, exist_ok=True)
    numbers = [int(p.name.removeprefix("run-")) for p in parent.glob("run-*")]
    run_dir = parent / f"run-{max(numbers, default=0) + 1:02d}"
    run_dir.mkdir()
    return run_dir


def _write_once(path: Path, data: bytes) -> None:
    with path.open("xb") as f:
        f.write(data)


def _write_json(path: Path, value: Any) -> None:
    _write_once(path, json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8"))


def _write_checksums(run_dir: Path) -> None:
    lines = [f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n" for p in sorted(run_dir.iterdir())]
    _write_once(run_dir / "sha256.txt", "".join(lines).encode("utf-8"))


async def execute_run(
    model: Model, prompt: str, run_dir: Path, *, settings: ModelSettings, facts: dict[str, Any]
) -> ModelResponse:
    _write_json(
        run_dir / "request.json",
        {
            **facts,
            "settings": settings,
            "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
            "started_at": datetime.now(UTC).isoformat(),
        },
    )
    try:
        response = await model_request(model, [ModelRequest.user_text_prompt(prompt)], model_settings=settings)
    except BaseException as error:
        _write_json(run_dir / "error.json", {"type": type(error).__name__, "message": str(error)})
        _write_checksums(run_dir)
        raise
    text = "".join(part.content for part in response.parts if part.part_kind == "text")
    _write_once(run_dir / "output.txt", text.encode("utf-8"))
    # A one-message history, unwrapped, so the file holds the response object itself.
    _write_once(run_dir / "response_raw.json", ModelMessagesTypeAdapter.dump_json([response], indent=2)[1:-1].strip())
    _write_checksums(run_dir)
    return response
