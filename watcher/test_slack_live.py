"""Run: python3 watcher/test_slack_live.py. Fake envelopes, a temp event log, and no real wake."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import fleetlib as fl  # noqa: E402
import slack_live as sl  # noqa: E402
import watch  # noqa: E402

KADE, CHLOE, BOB, TEAM = "U0KADE", "U0CHLOE", "U0BOB", "C0TEAM"
CFG = {"slack": {"user_id": KADE, "chloe_user_id": CHLOE, "workspace_url": "https://example.slack.com",
                 "bot_post_channels": {TEAM: "#team"}, "ignore_user_ids": []}}


def envelope(text: str, ts: str, channel: str = TEAM, channel_type: str = "channel", etype: str = "message") -> dict:
    event = {"type": etype, "user": BOB, "text": text, "ts": ts, "channel": channel, "channel_type": channel_type}
    return {"type": "events_api", "envelope_id": "env-" + ts, "payload": {"event": event}}


class SlackLiveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.saved = (fl.STATE, fl.EVENTS, fl.wake_chief, watch.in_wake_hours, watch.ooo_active,
                      watch.ensure_chief, watch.load_wstate)
        fl.STATE = Path(self.tmp.name)
        fl.EVENTS = fl.STATE / "events.jsonl"
        self.wakes: list[str] = []
        fl.wake_chief = lambda text, role="events": self.wakes.append(text) or True
        self.awake = True
        watch.in_wake_hours = lambda cfg: self.awake
        watch.ooo_active = lambda: False
        watch.ensure_chief = lambda fresh=False: None
        watch.load_wstate = lambda: {}

    def tearDown(self):
        (fl.STATE, fl.EVENTS, fl.wake_chief, watch.in_wake_hours, watch.ooo_active,
         watch.ensure_chief, watch.load_wstate) = self.saved
        self.tmp.cleanup()

    def feed(self, *envelopes: dict) -> None:
        sl.handle([it for it in (sl.to_item(e, CFG) for e in envelopes) if it], set(), None)

    def test_dm_wakes_once(self):
        dm = envelope("can you check the Acme sync?", "1796320000.000100", channel="D0DM", channel_type="im")
        self.feed(dm)
        self.feed(dm)  # Slack's retry of the same envelope
        self.assertEqual(len(self.wakes), 1)
        [ev] = fl.open_events()
        self.assertEqual((ev["kind"], ev["key"]), ("dm", "slack|D0DM|1796320000.000100"))

    def test_mention_wakes_once(self):
        tag = f"<@{CHLOE}> what is open on Acme?"
        self.feed(envelope(tag, "1796320000.000200", etype="app_mention"), envelope(tag, "1796320000.000200"))
        self.assertEqual(len(self.wakes), 1)
        [ev] = fl.open_events()
        self.assertEqual((ev["kind"], ev["key"]), ("mention", f"slack|{TEAM}|1796320000.000200"))

    def test_channel_message_recorded_without_wake(self):
        self.feed(envelope("standup is up", "1796320000.000300"))
        self.assertEqual(self.wakes, [])
        [ev] = fl.open_events()
        self.assertEqual((ev["kind"], ev["key"]), ("channel", f"slack|chan|{TEAM}|1796320000.000300"))
        self.assertIsNone(ev["delivered_at"])  # waits for the watcher's batch wake

    def test_message_the_poll_recorded_is_not_added(self):
        watch.record([{"source": "slack", "kind": "mention", "title": "from the poll",
                       "key": f"slack|{TEAM}|1796320000.000400"}])
        tag = envelope(f"<@{KADE}> can you look?", "1796320000.000400")
        self.assertEqual(sl.to_item(tag, CFG)["key"], f"slack|{TEAM}|1796320000.000400")
        self.feed(tag)
        self.assertEqual(len(fl.open_events()), 1)
        self.assertEqual(self.wakes, [])

    def test_nothing_outside_wake_hours(self):
        self.awake = False
        self.feed(envelope("hi", "1796320000.000500", channel="D0DM", channel_type="im"),
                  envelope("chatter", "1796320000.000600"))
        self.assertEqual((fl.open_events(), self.wakes), ([], []))


if __name__ == "__main__":
    unittest.main()
