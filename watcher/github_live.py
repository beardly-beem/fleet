#!/usr/bin/env python3
"""GitHub near-instant trigger (event-triggers plan, part 2). launchd keeps it running.

Every 60 seconds it runs the watcher's own GitHub query (gh api graphql, free) and records
review requests, CI failures, requested changes and filtered new review comments
(review_comments.py) on the user's PRs as events, with the watcher's keys, so an item never arrives twice. It wakes the events session only for those,
at most once a minute, and only in wake hours outside out-of-office. Everything else stays
with the 5-minute watcher run. No model is called when nothing is new.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone

import watch
from watch import fl

INTERVAL = 60  # seconds between polls
MIN_WAKE_GAP = 20  # seconds between wake-ups, counting the watcher's own (the user, 2026-12-03: was 60)
WAKE_NOTES = ("CI failing", "changes requested")


def wakes_chief(item: dict) -> bool:
    if item["kind"] in ("review_request", "review_comment"):
        return True
    return item["kind"] == "my_pr" and any(n in item.get("notes", []) for n in WAKE_NOTES)


def wake_due(pending: list[dict], last_wake: datetime | None, now: datetime) -> bool:
    return bool(pending) and (last_wake is None or (now - last_wake).total_seconds() >= MIN_WAKE_GAP)


def last_wake_at(own: datetime | None) -> datetime | None:
    """The later of this loop's last wake and the watcher's (watcher.json last_nag)."""
    theirs = watch.load_wstate().get("last_nag")
    times = [t for t in (own, fl.parse_ts(theirs) if theirs else None) if t]
    return max(times) if times else None


def tick(pending_ids: set[str], own_wake: datetime | None) -> datetime | None:
    """One poll. Returns the time of this loop's latest wake."""
    if not watch.in_wake_hours(fl.load_config()):
        return own_wake  # the 5-minute watcher records overnight items
    added = watch.record([it for it in watch.poll_github() if wakes_chief(it)])
    pending_ids.update(e["id"] for e in added)
    pending = [e for e in fl.open_events() if e["id"] in pending_ids and not e["delivered_at"]]
    pending_ids.intersection_update(e["id"] for e in pending)
    now = datetime.now(timezone.utc)
    if not wake_due(pending, last_wake_at(own_wake), now) or watch.ooo_active():
        return own_wake
    watch.ensure_chief()
    text = f"[github] {watch.describe_new(pending)} Run bin/events open and close every one with a disposition."
    if not fl.wake_chief(text):
        watch.log("github-live: could not reach the chief window; will retry next poll")
        return own_wake
    fl.mark_delivered([e["id"] for e in pending])
    pending_ids.clear()
    watch.log(text)
    return now


def main() -> None:
    pending_ids: set[str] = set()
    own_wake: datetime | None = None
    while True:
        try:
            own_wake = tick(pending_ids, own_wake)
        except Exception as err:  # one bad poll must not stop the loop
            watch.log(f"github-live: {err}")
        time.sleep(INTERVAL)


if __name__ == "__main__":
    main()
