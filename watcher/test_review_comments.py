"""Run: python3 watcher/test_review_comments.py. Uses a temp event log, never the fleet's."""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import fleetlib as fl  # noqa: E402
import review_comments as rc  # noqa: E402

USER = "user-example"
NOW = datetime(2026, 12, 3, 18, tzinfo=timezone.utc)
GREPTILE = {"__typename": "Bot", "login": "greptile-apps"}
HUMAN = {"__typename": "User", "login": "octo-reviewer"}
ME = {"__typename": "User", "login": USER}


def badge(p: str, text: str) -> str:
    return f'<a href=""><img alt="P{p}" src="https://greptile-static-assets.s3.amazonaws.com/badges/p{p}.svg?v=9" align="top"></a> **{text}**'


def comment(cid: int, author: dict, body: str, at: str = "2026-12-03T17:00:00Z") -> dict:
    return {"databaseId": cid, "url": f"https://github.com/example-org/example-repo/pull/1#discussion_r{cid}",
            "body": body, "createdAt": at, "author": author}


def pr(*threads: list[dict], reviews: list[dict] = ()) -> dict:
    """A fake GraphQL PullRequest node with the given review threads."""
    return {"url": "https://github.com/example-org/example-repo/pull/1", "title": "Fix the thing",
            "reviews": {"nodes": list(reviews)},
            "reviewThreads": {"nodes": [{"comments": {"nodes": t}} for t in threads]}}


class EventLog(unittest.TestCase):
    """Each test records into a temp event log, so a second poll shows what would re-fire."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.saved = fl.STATE, fl.EVENTS
        fl.STATE = Path(self.tmp.name)
        fl.EVENTS = fl.STATE / "events.jsonl"

    def tearDown(self):
        fl.STATE, fl.EVENTS = self.saved
        self.tmp.cleanup()


class Filter(EventLog):
    def recorded(self, *prs: dict) -> list[dict]:
        return fl.add_events(rc.events(list(prs), USER, NOW))

    def test_p1_greptile_fires_once(self):
        payload = pr([comment(1, GREPTILE, badge("1", "[GENERAL] Cache key ignores the user id"))])
        first = self.recorded(payload)
        self.assertEqual([e["key"] for e in first], ["gh|comment|1"])
        self.assertEqual(first[0]["kind"], "review_comment")
        self.assertIn("P1 finding", first[0]["title"])
        self.assertEqual(self.recorded(payload), [])

    def test_p2_greptile_does_not_fire(self):
        self.assertEqual(self.recorded(pr([comment(2, GREPTILE, badge("2", "[GENERAL] Style"))])), [])

    def test_human_comment_fires(self):
        self.assertEqual([e["key"] for e in self.recorded(pr([comment(3, HUMAN, "Why this default?")]))], ["gh|comment|3"])

    def test_user_own_comment_does_not_fire(self):
        self.assertEqual(self.recorded(pr([comment(4, ME, "Note to self")])), [])

    def test_comment_user_replied_to_does_not_fire(self):
        thread = [comment(5, GREPTILE, badge("1", "[GENERAL] Retry loop never backs off")),
                  comment(6, ME, "Fixed in 0a1b2c3d4e.", "2026-12-03T17:30:00Z")]
        self.assertEqual(self.recorded(pr(thread)), [])

    def test_human_review_body_fires(self):
        review = comment(7, HUMAN, "Looks close, one question inline.")
        self.assertEqual([e["key"] for e in self.recorded(pr(reviews=[review]))], ["gh|comment|7"])


AUTHOR = {"__typename": "User", "login": "sample-author"}
GHA = {"__typename": "Bot", "login": "github-actions"}
REVIEWED_URL = "https://github.com/example-org/example-repo/pull/4242"


def node(cid: int, author: dict, body: str, at: str) -> dict:
    return {"databaseId": cid, "url": f"{REVIEWED_URL}#discussion_r{cid}", "body": body, "createdAt": at, "author": author}


def reviewed_pr(*threads: list[dict], reviews: list[dict] = (), comments: list[dict] = (),
                verdict: tuple[str, str] | None = None, head_at: str = "2026-12-09T18:00:00Z") -> dict:
    """A fake PullRequest node from REVIEWED_QUERY: another author's PR that the user reviewed."""
    return {"url": REVIEWED_URL, "title": "Add a health check endpoint", "number": 4242, "author": AUTHOR,
            "commits": {"nodes": [{"commit": {"oid": "9f8e7d6c", "committedDate": head_at}}]},
            "latestOpinionatedReviews": {"nodes": [{"state": verdict[0], "submittedAt": verdict[1], "author": ME}]
                                         if verdict else []},
            "reviews": {"nodes": list(reviews)}, "comments": {"nodes": list(comments)},
            "reviewThreads": {"nodes": [{"comments": {"nodes": t}} for t in threads]}}


USER_NOTE = node(1000000101, ME, "This handles the happy path, but not a timeout.", "2026-12-09T18:22:40Z")
AUTHOR_REPLY = node(1000000202, AUTHOR, "Good catch. I added a timeout branch and a test.", "2026-12-09T18:42:54Z")


class ReviewedFilter(EventLog):
    now = datetime(2026, 12, 9, 19, tzinfo=timezone.utc)

    def recorded(self, *prs: dict) -> list[dict]:
        return fl.add_events(rc.reviewed_events(list(prs), USER, self.now))

    def test_reply_in_user_thread_fires_once(self):
        payload = reviewed_pr([USER_NOTE, AUTHOR_REPLY])
        first = self.recorded(payload)
        self.assertEqual([e["key"] for e in first], ["gh|comment|1000000202"])
        self.assertEqual(first[0]["kind"], "review_comment")
        self.assertTrue(first[0]["title"].startswith("Reply from sample-author on PR #4242 the user reviewed: Good catch."))
        self.assertEqual(self.recorded(payload), [])

    def test_no_fire_once_user_answered_or_for_bots_or_other_threads(self):
        user_again = node(1000000303, ME, "Fair, thanks.", "2026-12-09T18:50:00Z")
        bot = node(5, GREPTILE, badge("1", "[GENERAL] Finding"), "2026-12-09T18:45:00Z")
        other = [node(6, {"__typename": "User", "login": "another-dev"}, "Q", "2026-12-09T18:00:00Z"),
                 node(7, AUTHOR, "A", "2026-12-09T18:10:00Z")]
        self.assertEqual(self.recorded(reviewed_pr([USER_NOTE, AUTHOR_REPLY, user_again], [USER_NOTE, bot], other)), [])

    def test_author_conversation_after_user_fires(self):
        user_review = node(1, ME, "Two small notes, nothing blocking.", "2026-12-09T18:21:47Z")
        thread_reply_review = node(2, AUTHOR, "", "2026-12-09T18:41:09Z")
        earlier = node(3, AUTHOR, "Thanks for looking.", "2026-12-09T17:16:45Z")
        later = node(4, AUTHOR, "Thanks for the review. Follow-ups are in 1a2b3c4d5e.", "2026-12-09T18:41:11Z")
        ci = node(8, GHA, "Terraform Plan success", "2026-12-09T18:42:00Z")
        payload = reviewed_pr(reviews=[user_review, thread_reply_review], comments=[earlier, later, ci])
        self.assertEqual([e["key"] for e in self.recorded(payload)], ["gh|comment|4"])

    def test_push_after_changes_requested_fires_once(self):
        payload = reviewed_pr(verdict=("CHANGES_REQUESTED", "2026-12-09T18:22:57Z"), head_at="2026-12-09T18:33:12Z")
        self.assertEqual([e["key"] for e in self.recorded(payload)], [f"gh|push|{REVIEWED_URL}|9f8e7d6c"])
        self.assertEqual(self.recorded(payload), [])
        approved = reviewed_pr(verdict=("APPROVED", "2026-12-09T18:22:57Z"), head_at="2026-12-09T18:33:12Z")
        self.assertEqual(self.recorded(approved), [])

    def test_prs_in_both_searches_count_once(self):
        payload = reviewed_pr([USER_NOTE, AUTHOR_REPLY])
        data = {"reviewed": {"nodes": [payload]}, "commented": {"nodes": [payload, {}]}}
        self.assertEqual(len(rc.reviewed_prs(data)), 1)


if __name__ == "__main__":
    unittest.main()
