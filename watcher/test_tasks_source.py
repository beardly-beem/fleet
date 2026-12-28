"""Run: python3 watcher/test_tasks_source.py. Uses a temp event log, never the fleet's."""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import fleetlib as fl  # noqa: E402
import tasks_source as ts  # noqa: E402

START = "2026-12-01T10:00:00Z"
T0 = datetime(2026, 12, 1, 10, tzinfo=timezone.utc)
LIMIT = timedelta(hours=24)


def task(state: str, **fields) -> dict:
    return {"id": "tk_test", "linear": "END-1", "url": "https://linear.app/x", "state": state,
            "state_at": START, "last_activity": START, "history": [], **fields}


PLAN = task("proposed", plan="/tmp/p.md", history=[{"at": START, "kind": "status", "text": "plan ready for review"}])


class ReviewOverdue(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.saved = fl.STATE, fl.EVENTS
        fl.STATE = Path(self.tmp.name)
        fl.EVENTS = fl.STATE / "events.jsonl"

    def tearDown(self):
        fl.STATE, fl.EVENTS = self.saved
        self.tmp.cleanup()

    def recorded(self, t: dict, hours: int) -> list[dict]:
        return fl.add_events(ts.overdue_reviews([t], T0 + timedelta(hours=hours), LIMIT))

    def test_fires_once_after_24_hours(self):
        for t in (PLAN, task("needs_review")):
            with self.subTest(state=t["state"]):
                self.assertEqual(self.recorded(t, 23), [])
                first = self.recorded(t, 25)
                self.assertEqual([e["kind"] for e in first], ["review_overdue"])
                self.assertIn("1d 1h", first[0]["title"])
                self.assertEqual(self.recorded(t, 49), [])

    def test_new_wait_fires_again(self):
        self.recorded(task("needs_review"), 25)
        later = task("needs_review", state_at="2026-12-03T10:00:00Z")
        self.assertEqual(len(self.recorded(later, 73)), 1)

    def test_hold_skips_until_its_date(self):
        now = T0 + timedelta(days=2)
        self.assertEqual(ts.overdue_reviews([PLAN], now, LIMIT, {"tk_test": {"reason": "The user's hold"}}), [])
        self.assertEqual(ts.overdue_reviews([PLAN], now, LIMIT, {"tk_test": {"reason": "r", "until": "2026-12-04"}}), [])
        self.assertEqual(len(ts.overdue_reviews([PLAN], now, LIMIT, {"tk_test": {"reason": "r", "until": "2026-12-02"}})), 1)

    def test_not_waiting_on_user(self):
        for t in (task("proposed"), task("running"), task("pr_open")):
            self.assertEqual(ts.overdue_reviews([t], T0 + timedelta(days=5), LIMIT), [])


if __name__ == "__main__":
    unittest.main()
