#!/usr/bin/env python3
"""Stop hook: the chief may not end a turn while a delivered event is still open.

Implementers (FLEET_ROLE=implementer) may not end a turn without a status write:
`stop_gate.py --turn-start` runs on UserPromptSubmit and records when the turn began,
and the Stop check passes once the task has a status line at or after that time.

Only applies to the chief's events session (FLEET_ROLE=chief and FLEET_SESSION=events, set
by the launch command). The user's chat pane (FLEET_SESSION=chat) and maintenance sessions in this
folder are not gated. The chat pane can still close an event it handles with bin/events close.

After 3 blocks in a row it lets the turn end, so a stuck model cannot loop forever.
The watcher then re-nags about the open events after renag_minutes.
"""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
import fleetlib as fl  # noqa: E402

MAX_BLOCKS = 3
COUNTER = fl.STATE / "stop_blocks"


TURNS = fl.STATE / "turns"


def implementer_gate(turn_start: bool) -> None:
    sys.path.insert(0, str(fl.ROOT / "lib"))
    import tasks as tk

    tid = os.environ.get("FLEET_TASK", "")
    stamp = TURNS / f"{tid}.start"
    counter = TURNS / f"{tid}.blocks"
    if turn_start:
        TURNS.mkdir(parents=True, exist_ok=True)
        stamp.write_text(fl.now())
        counter.unlink(missing_ok=True)
        sys.exit(0)
    try:
        task = tk.get(tid)
    except KeyError:
        sys.exit(0)
    started = stamp.read_text().strip() if stamp.exists() else ""
    if task["state"] in tk.TERMINAL or (task.get("last_status_at") or "") >= started:
        counter.unlink(missing_ok=True)
        sys.exit(0)
    blocks = int(counter.read_text()) if counter.exists() else 0
    if blocks >= MAX_BLOCKS:
        counter.unlink(missing_ok=True)
        sys.exit(0)
    TURNS.mkdir(parents=True, exist_ok=True)
    counter.write_text(str(blocks + 1))
    print(json.dumps({
        "decision": "block",
        "reason": (
            f"Write your status before stopping: {tk.TASKS_BIN} status {tid} \"<what happened, what is next>\". "
            "The board and the stall check read it."
        ),
    }))
    sys.exit(0)


def main() -> None:
    json.load(sys.stdin)
    if os.environ.get("FLEET_ROLE") == "implementer":
        implementer_gate("--turn-start" in sys.argv)
    if os.environ.get("FLEET_ROLE") != "chief" or os.environ.get("FLEET_SESSION") != "events":
        sys.exit(0)

    open_evs = fl.open_events(delivered_only=True)
    if not open_evs:
        COUNTER.unlink(missing_ok=True)
        sys.exit(0)

    blocks = int(COUNTER.read_text()) if COUNTER.exists() else 0
    if blocks >= MAX_BLOCKS:
        COUNTER.unlink(missing_ok=True)
        sys.exit(0)
    COUNTER.write_text(str(blocks + 1))

    lines = [f"- {e['id']} [{e['source']}/{e['kind']}] {e['title']}" for e in open_evs[:15]]
    more = f"\n...and {len(open_evs) - 15} more" if len(open_evs) > 15 else ""
    print(
        json.dumps(
            {
                "decision": "block",
                "reason": (
                    f"{len(open_evs)} delivered event(s) are still open. Close every one with "
                    f"bin/events close <id> <{'|'.join(fl.DISPOSITIONS)}> \"note\" before stopping. "
                    "If you cannot decide one, write a card and close it as card.\n" + "\n".join(lines) + more
                ),
            }
        )
    )


if __name__ == "__main__":
    main()
