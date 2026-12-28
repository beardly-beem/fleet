#!/usr/bin/env python3
"""The agent's answer in a card's Tell the agent panel (the user, 2026-12-02).

Usage: python3 ~/fleet/out/board/card_reply.py <card id> "<reply text, Markdown ok>"
   or: python3 ~/fleet/out/board/card_reply.py <card id> --file <path to a text file>

Appends {at, text} to the card's "thread" list in out/cards/<id>.json. The board shows it in the panel.
"""
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

CARDS = Path(os.environ.get("CARDS_DIR", Path(__file__).resolve().parents[1] / "cards"))

args = sys.argv[1:]
if len(args) == 3 and args[1] == "--file":
    cid, text = args[0], Path(args[2]).read_text().strip()
elif len(args) == 2:
    cid, text = args[0], args[1].strip()
else:
    raise SystemExit(__doc__)
if not re.fullmatch(r"[A-Za-z0-9_.-]+", cid) or not (CARDS / f"{cid}.json").exists():
    raise SystemExit(f"no card {cid}")
if not text:
    raise SystemExit("empty reply")
path = CARDS / f"{cid}.json"
card = json.loads(path.read_text())
card.setdefault("thread", []).append({"at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "text": text[:20_000]})
tmp = path.with_suffix(".json.tmp")
tmp.write_text(json.dumps(card, indent=1))
tmp.replace(path)
print(f"posted to card {cid}")
