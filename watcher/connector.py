"""Call claude.ai connectors (Slack, Calendar, Superhuman...) from the watcher.

Connectors only exist inside Claude, so each call runs one short headless Haiku
session that makes exactly one tool call. The watcher reads the raw tool result
from the stream itself. The model never summarizes or rewrites anything.

One call per session keeps cost flat (a result is read once, not re-read each
turn) and makes a skipped call impossible.
"""

from __future__ import annotations

import time
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import fleetlib as fl

# Run headless Claude outside the fleet folder so it loads no fleet CLAUDE.md, hooks or settings.
WORKDIR = Path.home() / "Library" / "Caches" / "fleet-connector"


def run_calls(calls: list[tuple[str, dict]], log, label: str, paginate: bool = False) -> list[tuple[dict, str]]:
    """Run each (tool_name, args) in its own session, in parallel. Return [(args, result_text)].

    Raises if any call returned nothing, so callers never advance a checkpoint past
    data they did not see.
    """
    with ThreadPoolExecutor(max_workers=6) as pool:
        runs = list(pool.map(lambda c: _run_one(c[0], c[1], paginate), calls))
    out: list[tuple[dict, str]] = []
    total = 0.0
    failed = []
    for (name, args), (results, cost, err, _inputs) in zip(calls, runs):
        total += cost or 0.0
        if not results:
            failed.append(f"{name.split('__')[-1]} {json.dumps(args)[:60]}: {err}")
        out += [(args, r) for r in results]
    log(f"{label}: {len(calls)} call(s), cost ${total:.4f}")
    if failed:
        raise RuntimeError(f"{label}: some calls returned nothing, keeping the old checkpoint: " + " || ".join(failed))
    return out


def call_once(name: str, args: dict) -> dict:
    """One tool call. Returns {results, cost, err, sent_args}: sent_args is what the model actually passed."""
    results, cost, err, inputs = _run_one(name, args, False)
    return {"results": results, "cost": cost, "err": err, "sent_args": inputs[0] if inputs else None}


def _run_one(name: str, args: dict, paginate: bool) -> tuple[list[str], float | None, str, list[dict]]:
    cfg = fl.load_config()["connector"]
    claude = fl.load_config()["claude_bin"]
    WORKDIR.mkdir(parents=True, exist_ok=True)
    more = (
        " If the result says more pages exist and gives a cursor or page token, call the same tool again "
        "with the same arguments plus that cursor or token, until no pages remain."
        if paginate
        else ""
    )
    prompt = (
        f"Call {name} once with exactly these arguments: {json.dumps(args)}.{more} "
        "Make no other calls. Then reply with the single word DONE."
    )
    cmd = [
        claude, "-p",
        "--model", cfg["model"],
        "--output-format", "stream-json", "--verbose",
        "--permission-mode", "dontAsk",
        "--allowedTools", name,
        "--no-session-persistence",
        "--max-budget-usd", str(cfg["max_budget_usd"]),
        "--", prompt,
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=180, cwd=WORKDIR, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as err:
        # The user, 2026-12-03: keep what a hung call printed.
        def _tail(b):
            return (b.decode(errors="replace") if isinstance(b, bytes) else (b or ""))[-2000:]
        try:
            with open(Path(__file__).resolve().parent.parent / "state" / "connector-timeouts.log", "a") as f:
                f.write(f"--- {time.strftime('%Y-%m-%dT%H:%M:%S%z')} {name}\nstdout: {_tail(err.stdout)}\nstderr: {_tail(err.stderr)}\n")
        except OSError:
            pass
        return [], None, "timed out", []
    results: list[str] = []
    inputs: list[dict] = []
    cost = None
    for line in r.stdout.splitlines():
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        if msg.get("type") == "result":
            cost = msg.get("total_cost_usd")
        content = (msg.get("message") or {}).get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if block.get("type") == "tool_use" and block.get("name") == name:
                inputs.append(block.get("input", {}))
            if block.get("type") == "tool_result" and not block.get("is_error"):
                text = block.get("content")
                if isinstance(text, list):
                    text = "".join(c.get("text", "") for c in text if isinstance(c, dict))
                if text:
                    results.append(text)
    err = "" if results else f"exit {r.returncode}: {(r.stderr.strip() or r.stdout.strip())[-200:]}"
    return results, cost, err, inputs
