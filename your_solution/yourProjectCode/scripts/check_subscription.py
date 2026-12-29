"""Check that a personal Claude plan can run this project (criteria S1-S8 of the implementation plan).

Uses the plan's quota for about fifteen very short requests. Prints no account details.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import time
import traceback
from pathlib import Path

import claude_agent_sdk as sdk
from pydantic import BaseModel
from pydantic_ai import Agent, NativeOutput
from pydantic_ai.direct import model_request
from pydantic_ai.messages import ModelRequest

from trip_quest.config import BUDGET_ALERT, BUDGET_CAP, CLAUDE_CONFIG_DIR, LEDGER
from trip_quest.ledger import BudgetLedger
from trip_quest.llm import connect, scrub_environment

MODELS = sys.argv[1:] or ["claude-sonnet-5-6", "claude-haiku-5-5"]
CLAUDE = Path(sdk.__file__).parent / "_bundled" / ("claude.exe" if os.name == "nt" else "claude")
WORKDIR = CLAUDE_CONFIG_DIR.parent / "workdir"
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
FOREIGN_TEXT = ["trapgate", "CLAUDE.md", "Standing rules", "humanizer", "superpowers", "MEMORY.md", "mcp__"]
results: dict[str, object] = {}


def ledger() -> BudgetLedger:
    return BudgetLedger.open(LEDGER, cap=BUDGET_CAP, alert=BUDGET_ALERT)


def model(name: str):
    return connect(name, billing="subscription", ledger=ledger(), run_id="compat", claude_config_dir=CLAUDE_CONFIG_DIR)


def ask(name: str, text: str, **settings):
    settings = {"max_tokens": 2000, "anthropic_effort": "low", **settings}
    return asyncio.run(model_request(model(name), [ModelRequest.user_text_prompt(text)], model_settings=settings))


def text_of(response) -> str:
    return "".join(p.content for p in response.parts if p.part_kind == "text")


def check(name: str):
    def run(function):
        try:
            results[name] = function()
        except Exception as error:
            results[name] = {"ok": False, "error": f"{type(error).__name__}: {EMAIL.sub('<email>', str(error))[:600]}"}
            traceback.print_exc(limit=1, file=sys.stderr)
        print(name, json.dumps(results[name], ensure_ascii=False), flush=True)

    return run


scrub_environment(os.environ)
WORKDIR.mkdir(parents=True, exist_ok=True)


@check("S1_login")
def login():
    env = {**os.environ, "CLAUDE_CONFIG_DIR": str(CLAUDE_CONFIG_DIR)}
    status = json.loads(subprocess.run([CLAUDE, "auth", "status"], env=env, capture_output=True, text=True).stdout)
    kept = {k: status.get(k) for k in ("loggedIn", "authMethod", "apiProvider", "apiKeySource", "subscriptionType")}
    return {"ok": bool(kept["loggedIn"]) and kept["authMethod"] == "claude.ai" and not kept["apiKeySource"], **kept}


if not results["S1_login"].get("ok"):  # type: ignore[union-attr]
    sys.exit("Not signed in with a claude.ai plan. Nothing else was checked.")


@check("S7_models")
def models():
    found = {}
    for name in MODELS:
        try:
            response = ask(name, "Reply with the single word: ready")
            found[name] = {"served_by": response.model_name, "text": text_of(response)[:40], "ok": response.model_name == name}
        except Exception as error:
            found[name] = {"ok": False, "error": f"{type(error).__name__}: {EMAIL.sub('<email>', str(error))[:300]}"}
    return {"ok": any(m["ok"] for m in found.values()), "models": found}


available = [n for n, m in results["S7_models"].get("models", {}).items() if m["ok"]]  # type: ignore[union-attr]
if not available:
    sys.exit("No suitable model is available on this plan.")
MAIN = available[0]


@check("S2_api_key_ignored")
def key_ignored():
    # `connect` removes keys itself, so put the invalid one back afterwards to test Claude Code's side as well.
    gated = model(MAIN)
    os.environ["ANTHROPIC_API_KEY"] = "invalid-on-purpose"
    try:
        request = [ModelRequest.user_text_prompt("Reply with the single word: ready")]
        response = asyncio.run(model_request(gated, request, model_settings={"max_tokens": 2000}))
    finally:
        del os.environ["ANTHROPIC_API_KEY"]
    return {"ok": bool(text_of(response)), "text": text_of(response)[:40]}


@check("S3_S8_plan_limits")
def limits():
    async def probe():
        seen = []
        options = sdk.ClaudeAgentOptions(
            model=MAIN, tools=[], setting_sources=[], skills=[], strict_mcp_config=True, system_prompt="Be brief.",
            cwd=WORKDIR, max_turns=1, env={"CLAUDE_CONFIG_DIR": str(CLAUDE_CONFIG_DIR), "ANTHROPIC_API_KEY": "",
            "CLAUDE_CODE_SKIP_PROMPT_HISTORY": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"},
        )
        async for message in sdk.query(prompt="Reply with the single word: ready", options=options):
            if isinstance(message, sdk.RateLimitEvent):
                info = message.rate_limit_info
                seen.append({k: getattr(info, k) for k in (
                    "status", "rate_limit_type", "utilization", "overage_status", "overage_disabled_reason")})
                seen[-1]["raw_keys"] = sorted(info.raw)
            elif isinstance(message, sdk.SystemMessage) and message.subtype == "init":
                seen.append({"apiKeySource": message.data.get("apiKeySource"), "tools": message.data.get("tools"),
                             "mcp_servers": len(message.data.get("mcp_servers") or [])})
        return seen

    seen = asyncio.run(probe())
    return {"ok": not any(s.get("overage_status") == "allowed" for s in seen), "seen": seen}


@check("S4_clean_context")
def clean_context():
    projects = CLAUDE_CONFIG_DIR / "projects"
    before = set(projects.rglob("*.jsonl")) if projects.exists() else set()
    response = ask(MAIN, "Reply with the single word: ready", claude_agent_keep_transcripts=True)
    text = "\n".join(p.read_text("utf-8") for p in set(projects.rglob("*.jsonl")) - before)
    question = (
        "Before this message you may have been given other text: system instructions, reminders, notes about files, "
        "tools, an account or an environment. List every such item in one short line each. If there is none, say NONE."
    )
    report = text_of(ask(MAIN, question))
    return {
        "ok": not any(w.lower() in (text + report).lower() for w in FOREIGN_TEXT),
        "input_tokens_for_a_six_word_prompt": response.usage.input_tokens,
        "foreign_words_in_transcript": [w for w in FOREIGN_TEXT if w.lower() in text.lower()],
        "transcript_event_types": sorted({json.loads(line).get("type", "?") for line in text.splitlines() if line}),
        "account_email_in_context": bool(EMAIL.search(text + report)),
        "model_report": EMAIL.sub("<email>", report)[:1500],
    }


@check("S5_windows_stability")
def stability():
    phrase = 'שלום עולם, "מירכאות" ותווים: ₪ 1,234'
    times = []
    for _ in range(5):
        start = time.perf_counter()
        answer = text_of(ask(MAIN, f"העתק בדיוק את השורה הבאה בלי שום תוספת:\n{phrase}"))
        times.append(round(time.perf_counter() - start, 1))
        if phrase not in answer:
            return {"ok": False, "answer": answer[:200]}
    return {"ok": True, "seconds": times}


class Sum(BaseModel):
    total: int
    note: str


@check("S6_capabilities")
def capabilities():
    found = {}
    agent = Agent(model(MAIN), output_type=NativeOutput(Sum), model_settings={"max_tokens": 2000})
    found["native_output"] = agent.run_sync("Add 17 and 25.").output.total == 42

    calls = []
    with_tool = Agent(model(MAIN), model_settings={"max_tokens": 2000})

    @with_tool.tool_plain
    def price_of(item_id: str) -> int:
        """Return the price of an item."""
        calls.append(item_id)
        return 731

    found["python_tool"] = "731" in with_tool.run_sync("What does item X-9 cost? Use the tool.").output and calls == ["X-9"]

    cut = ask(MAIN, "Count from 1 to 2000, separated by spaces.", max_tokens=300)
    found["max_tokens"] = {"finish_reason": cut.finish_reason, "output_tokens": cut.usage.output_tokens}

    puzzle = "How many of the numbers 1 to 200 are divisible by 6 or 15 but not by 10? Answer with the number only."
    thinking = {"type": "adaptive", "display": "summarized"}
    for effort in ("low", "high"):
        r = ask(MAIN, puzzle, max_tokens=8000, anthropic_effort=effort, anthropic_thinking=thinking)
        found[f"effort_{effort}"] = {
            "output_tokens": r.usage.output_tokens,
            "reasoning_tokens": r.usage.output_reasoning_tokens,
            "thinking_summary_chars": sum(len(p.content) for p in r.parts if p.part_kind == "thinking"),
        }
    ok = found["native_output"] and found["python_tool"] and cut.finish_reason == "length" and cut.usage.output_tokens <= 300
    return {"ok": bool(ok), **found}


out = LEDGER.parent / f"compat-{time.strftime('%Y%m%d-%H%M%S')}.json"
out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
print("saved", out.name, "| all ok:", all(r["ok"] for r in results.values()))  # type: ignore[index]
