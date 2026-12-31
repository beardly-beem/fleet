"""Mail source for the watcher, through the claude.ai Superhuman Mail connector (see connector.py).

Superhuman reads the user's work mailbox (config mail.account). (The Gmail connector is signed in to a different
account, so the fleet never uses it.)

Each poll makes two searches over the window since the last poll:
  email        - unread inbox mail from a person outside mail.internal_domains
  email_reply  - a new message from someone else on any thread the user has sent to, old or snoozed
Superhuman's "Other" split (newsletters, notifications) and automated senders are skipped.
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timedelta, timezone

import fleetlib as fl
from connector import run_calls

LIST = "mcp__claude_ai_Superhuman_Mail__list_threads"
STATE_FILE = fl.STATE / "mail.json"
BOT_RE = re.compile(
    r"(no-?reply|do-?not-?reply|notifications?|notify|mailer-daemon|postmaster|bounce|alerts?|updates?|"
    r"calendar-notification|newsletter|marketing|support@|billing@|receipts?@|security@)",
    re.I,
)
EMAIL_RE = re.compile(r"[\w.+-]+@[\w.-]+\.\w+")


def load_state() -> dict:
    return json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}


def save_state(s: dict) -> None:
    STATE_FILE.write_text(json.dumps(s, indent=2))


def address(sender: str) -> str:
    m = EMAIL_RE.search(sender or "")
    return m.group(0).lower() if m else (sender or "").lower()


def thread_url(account: str, thread_id: str) -> str:
    return f"https://mail.google.com/mail/u/{account}/#all/{thread_id}"


def last_message(thread: dict) -> dict:
    msgs = thread.get("messages") or []
    by_id = {m.get("message_id"): m for m in msgs}
    return by_id.get(thread.get("last_message_id")) or (msgs[-1] if msgs else {})


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def snippet(text: str, n: int = 140) -> str:
    text = " ".join((text or "").replace("͏", " ").replace("­", " ").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def build_items(unread: list[dict], sent: list[dict], cfg: dict, window_start: float) -> list[dict]:
    me = cfg["account"].lower()
    internal = [d.lower() for d in cfg["internal_domains"]]
    items: dict[str, dict] = {}

    def make(t: dict, m: dict, kind: str) -> dict:
        sender = address(m.get("from", ""))
        subject = t.get("subject") or m.get("subject") or "(no subject)"
        what = "Reply from" if kind == "email_reply" else "Email from"
        return {
            "source": "email",
            "kind": kind,
            "title": f"{what} {sender}: {subject} ({snippet(m.get('snippet') or t.get('snippet'), 120)})",
            "url": thread_url(me, t["thread_id"]),
            "key": f"mail|{m.get('message_id') or t.get('last_message_id')}",
            "detail": (
                f"thread_id={t['thread_id']} message_id={m.get('message_id', '')} from={sender} "
                f"to={', '.join(m.get('to') or [])} sent_at={m.get('sent_at', '')}\n"
                f"Snippet: {snippet(m.get('snippet') or t.get('snippet'), 600)}"
            ),
        }

    def recent(m: dict) -> bool:
        try:
            return datetime.fromisoformat(m.get("sent_at", "").replace("Z", "+00:00")).timestamp() >= window_start
        except ValueError:
            return True

    for t in unread:
        m = last_message(t)
        sender = address(m.get("from", ""))
        domain = sender.rsplit("@", 1)[-1]
        if not m or sender == me or not recent(m):
            continue
        if "Other" in (t.get("splits") or []) or BOT_RE.search(sender):
            continue
        if domain in internal:
            continue
        it = make(t, m, "email")
        items[it["key"]] = it

    for t in sent:
        m = last_message(t)
        sender = address(m.get("from", ""))
        if not m or sender == me or not recent(m) or BOT_RE.search(sender):
            continue
        # The user, 2026-11-30: only threads the user wrote on earlier (catches old and snoozed threads).
        earlier = [x for x in (t.get("messages") or []) if x.get("message_id") != m.get("message_id")]
        if not any(address(x.get("from", "")) == me for x in earlier) and "SENT" not in (t.get("labels") or []):
            continue
        it = make(t, m, "email_reply")
        items[it["key"]] = it  # a reply on the user's thread wins over the plain inbox item

    return list(items.values())


def poll(log) -> list[dict]:
    cfg = fl.load_config()["mail"]
    state = load_state()
    now = time.time()

    if not state.get("last_check"):
        state["last_check"] = now
        save_state(state)
        log("mail: first run, starting from now")
        return []
    if now - state["last_check"] < cfg["interval_minutes"] * 60 - 30:
        return []

    window_start = state["last_check"] - 600  # 10 minutes of overlap; the event log drops repeats
    since = iso(window_start)
    common = {"start_date": since, "limit": 50, "sort": "newest"}
    calls = [
        (LIST, {**common, "labels": ["INBOX"], "is_unread": True}),
        (LIST, {**common}),  # every thread with a new message; build_items keeps the ones the user wrote on
    ]
    results = run_calls(calls, log, "mail", paginate=True)
    unread, sent = [], []
    for args, raw in results:
        threads = json.loads(raw).get("threads", [])
        (sent if "labels" not in args else unread).extend(threads)

    items = build_items(unread, sent, cfg, window_start)
    state["last_check"] = now
    save_state(state)
    return items
