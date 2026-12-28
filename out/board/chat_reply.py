#!/usr/bin/env python3
"""The agent's answer in the board chat (the user, 2026-12-01).

Usage: python3 ~/fleet/out/board/chat_reply.py "<reply text, Markdown ok>"
   or: python3 ~/fleet/out/board/chat_reply.py --file <path to a text file>

Appends {from: "chloe"} to out/board/chat.jsonl, which the board's Chat view shows.
"""
import fcntl
import json
import secrets
import sys
from datetime import datetime, timezone
from pathlib import Path

LOG = Path(__file__).resolve().parent / "chat.jsonl"

args = sys.argv[1:]
if len(args) == 2 and args[0] == "--file":
    text = Path(args[1]).read_text().strip()
elif len(args) == 1:
    text = args[0].strip()
else:
    raise SystemExit(__doc__)
if not text:
    raise SystemExit("empty reply")
rec = {"id": secrets.token_hex(6), "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
       "from": "chloe", "text": text[:20_000], "files": []}
LOG.parent.mkdir(parents=True, exist_ok=True)
with LOG.open("a") as f:
    fcntl.flock(f, fcntl.LOCK_EX)
    f.write(json.dumps(rec) + "\n")
print("posted to the board chat")
