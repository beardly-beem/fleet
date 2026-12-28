#!/usr/bin/env python3
"""Pull one day's conversation out of the fleet's Claude Code session logs, for the nightly session summary.

Usage: python3 out/tools/session_digest.py YYYY-MM-DD [out_dir]

For every fleet session (the chief, chat and events sessions, lane worktrees, and their subagents)
that has messages on that Mountain-time day, writes <out_dir>/<session label>.txt with the user's and the
board's messages, the session's text replies, and the names of tools it used, in order. Tool inputs
and outputs are left out. Each file is capped, keeping the start and the end. Local only: the output
holds customer details, so it stays in out/tmp and is deleted after summarizing.
"""
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

PROJECTS = Path.home() / ".claude" / "projects"
# Claude Code names a project folder after its path with "/" as "-", for example -Users-<you>-fleet.
HOME_TAG = str(Path.home()).replace("/", "-") + "-"
MT = timezone(timedelta(hours=-7))
CAP = 60_000
SKIP = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)


def fleet_dirs():
    for d in sorted(PROJECTS.iterdir()):
        if d.is_dir() and d.name.startswith(HOME_TAG + "fleet") and "Caches" not in d.name:
            yield d


def text_of(content):
    if isinstance(content, str):
        return content
    parts = []
    for c in content or []:
        if isinstance(c, dict) and c.get("type") == "text":
            parts.append(c.get("text", ""))
    return "\n".join(parts)


def main():
    day = sys.argv[1]
    out = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(__file__).resolve().parents[1] / "tmp" / "sessions" / day
    out.mkdir(parents=True, exist_ok=True)
    start = datetime.fromisoformat(day).replace(tzinfo=MT)
    end = start + timedelta(days=1)
    written = 0
    for d in fleet_dirs():
        for f in sorted(d.rglob("*.jsonl")):
            lines, label, tools = [], None, []
            for raw in f.open(errors="ignore"):
                try:
                    r = json.loads(raw)
                except ValueError:
                    continue
                if r.get("type") == "agent-name":
                    label = r.get("agentName")
                ts = r.get("timestamp")
                if not ts or r.get("type") not in ("user", "assistant"):
                    continue
                t = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                if not (start <= t < end):
                    continue
                msg = r.get("message") or {}
                content = msg.get("content")
                if r["type"] == "user":
                    if isinstance(content, list) and any(isinstance(c, dict) and c.get("type") == "tool_result" for c in content):
                        continue
                    txt = SKIP.sub("", text_of(content)).strip()
                    if txt:
                        if tools:
                            lines.append(f"  [tools: {', '.join(tools)}]")
                            tools = []
                        lines.append(f"{t.astimezone(MT):%H:%M} IN: {txt[:3000]}")
                else:
                    for c in content or []:
                        if not isinstance(c, dict):
                            continue
                        if c.get("type") == "tool_use":
                            tools.append(c.get("name", "?").split("__")[-1])
                        elif c.get("type") == "text" and c.get("text", "").strip():
                            if tools:
                                lines.append(f"  [tools: {', '.join(tools)}]")
                                tools = []
                            lines.append(f"{t.astimezone(MT):%H:%M} OUT: {c['text'].strip()[:3000]}")
            if tools:
                lines.append(f"  [tools: {', '.join(tools)}]")
            if not lines:
                continue
            body = "\n".join(lines)
            if len(body) > CAP:
                body = body[: CAP // 2] + "\n\n[... middle of the day cut ...]\n\n" + body[-CAP // 2:]
            name = f"{d.name.replace(HOME_TAG, '')}__{label or f.stem[:8]}__{f.stem[:8]}.txt"
            (out / name).write_text(f"# {d.name} {f.name} ({label or 'no name'})\n\n{body}\n")
            written += 1
    print(f"{written} session file(s) for {day} in {out}")


if __name__ == "__main__":
    main()
