#!/usr/bin/env python3
"""Slack instant trigger (event-triggers plan, part 1, phase A). launchd keeps it running.

Holds a Socket Mode connection with Chloe's Slack app (an outbound websocket, nothing opened to
the internet) and acks every envelope. Each message becomes a watcher item with slack_source.py's
kinds and keys, so the 15-minute poll and this listener never record one message twice:
  - a DM to Chloe, or a tag of Chloe or the user, is a direct ask (slack/dm, slack/mention). It is
    recorded and wakes the events session right away, at most once a minute, outside out-of-office.
  - any other channel message is recorded as slack/channel and goes out with the next watcher batch.
Outside wake hours nothing is recorded. The poll picks those messages up in the morning.
The app token is read at start through bin/fleet-secret and never printed, logged or stored.
Runs under the fleet venv .venv-slack (slack_sdk).
"""

from __future__ import annotations

import json
import logging
import queue
import time
from datetime import datetime, timezone

import watch
from github_live import last_wake_at, wake_due
from slack_source import passes_filter, snippet
from watch import fl

APP_TOKEN_REF = "op://Shared with Chloe/Chloe Keys/Slack app token"
WAKE_KINDS = ("dm", "mention")
KEEP_SUBTYPES = (None, "bot_message", "thread_broadcast", "file_share", "me_message")
TICK = 5  # seconds the main loop waits for an envelope before it checks wakes and the connection
BEAT_EVERY = 60  # seconds between heartbeats while connected
BACKOFF = (5, 300)  # first and longest wait between reconnect attempts


# ---------- envelope to watcher item (pure) ----------


def permalink(base: str, cid: str, ts: str, thread_ts: str | None) -> str:
    url = f"{base}/archives/{cid}/p{ts.replace('.', '')}"
    return url + (f"?thread_ts={thread_ts}&cid={cid}" if thread_ts and thread_ts != ts else "")


def to_item(envelope: dict, cfg: dict) -> dict | None:
    """One Socket Mode envelope as a watcher item, or None when the poll would not record it either."""
    if envelope.get("type") != "events_api":
        return None
    ev = envelope.get("payload", {}).get("event", {})
    if ev.get("type") not in ("message", "app_mention") or ev.get("subtype") not in KEEP_SUBTYPES:
        return None
    sc = cfg["slack"]
    chloe, user = sc.get("chloe_user_id", ""), sc["user_id"]
    uid, cid, ts = ev.get("user") or ev.get("bot_id", ""), ev.get("channel", ""), ev.get("ts", "")
    text = " ".join(ev.get("text", "").split())
    if not (cid and ts) or uid in {chloe, *sc.get("ignore_user_ids", [])} or text.startswith("Chloe here, the user's agent"):
        return None

    where = "DM" if ev.get("channel_type") == "im" else sc.get("bot_post_channels", {}).get(cid, cid)
    if where == "DM":
        kind = "dm"
    elif f"<@{chloe}>" in text or (uid != user and f"<@{user}>" in text):
        kind = "mention"
    else:
        kind = "channel"
    # Like the poll: bot posts count only as tags or in #agents-* channels.
    bot_chans = sc.get("bot_channels", {})
    if ev.get("bot_id") and kind != "mention" and not where.startswith("#agents-") and cid not in bot_chans:
        return None
    if cid in bot_chans and kind == "channel" and not passes_filter(bot_chans[cid], text, sc):
        return None

    who = (ev.get("user_profile") or {}).get("real_name") or uid
    url = permalink(sc["workspace_url"], cid, ts, ev.get("thread_ts"))
    if kind == "channel":
        return {"source": "slack", "kind": kind, "title": f"1 new message(s) in {where} from {who}", "url": url,
                "key": f"slack|chan|{cid}|{ts}", "detail": f"{who}: {snippet(text, 100)}"}
    return {"source": "slack", "kind": kind, "title": f"{who} in {where}: {snippet(text)}", "url": url,
            "key": f"slack|{cid}|{ts}"}


# ---------- record and wake ----------


def handle(items: list[dict], pending_ids: set[str], own_wake: datetime | None) -> datetime | None:
    """Record items, then wake the chief for open direct asks. Returns the time of this loop's latest wake."""
    if not watch.in_wake_hours(fl.load_config()):
        return own_wake
    added = watch.record(items) if items else []
    pending_ids.update(e["id"] for e in added if e["kind"] in WAKE_KINDS)
    if not pending_ids:
        return own_wake
    pending = [e for e in fl.open_events() if e["id"] in pending_ids and not e["delivered_at"]]
    pending_ids.intersection_update(e["id"] for e in pending)
    now = datetime.now(timezone.utc)
    if not wake_due(pending, last_wake_at(own_wake), now) or watch.ooo_active():
        return own_wake
    watch.ensure_chief()
    text = f"[slack] {watch.describe_new(pending)} Run bin/events open and close every one with a disposition."
    if not fl.wake_chief(text):
        watch.log("slack-live: could not reach the chief window; will retry")
        return own_wake
    fl.mark_delivered([e["id"] for e in pending])
    pending_ids.clear()
    watch.log(text)
    return now


def beat() -> None:
    """Heartbeat, written each minute while connected, for a board warning when the listener goes quiet."""
    (fl.STATE / "slack-live.json").write_text(json.dumps({"last_ok": fl.now()}))


# ---------- Socket Mode connection ----------


def make_client(token: str, inbox: queue.Queue):
    """A Socket Mode client that acks every envelope and hands it to the main loop."""
    from slack_sdk.socket_mode.builtin import SocketModeClient

    quiet = logging.getLogger("slack-live")
    quiet.addHandler(logging.NullHandler())
    quiet.propagate = False
    # The main loop reconnects with backoff, so the SDK's own reconnect is off.
    client = SocketModeClient(app_token=token, logger=quiet, auto_reconnect_enabled=False)

    def on_envelope(c, envelope: dict, _raw: str) -> None:
        if envelope.get("envelope_id"):
            c.send_socket_mode_response({"envelope_id": envelope["envelope_id"]})
        inbox.put(envelope)

    client.message_listeners.append(on_envelope)
    return client


def main() -> None:
    token = fl.op_secret(APP_TOKEN_REF)
    if not token:
        raise SystemExit("slack-live: bin/fleet-secret could not read the Slack app token")
    inbox: queue.Queue = queue.Queue()
    client = make_client(token, inbox)
    pending_ids: set[str] = set()
    own_wake: datetime | None = None
    delay, last_beat = BACKOFF[0], 0.0
    while True:
        if not client.is_connected():
            try:
                client.connect_to_new_endpoint()
                watch.log("slack-live: connected")
                delay = BACKOFF[0]
            except Exception as err:
                watch.log(f"slack-live: connect failed ({type(err).__name__}: {err}); retry in {delay}s")
                time.sleep(delay)
                delay = min(delay * 2, BACKOFF[1])
                continue
        envelopes = []
        try:
            envelopes.append(inbox.get(timeout=TICK))
            while True:
                envelopes.append(inbox.get_nowait())
        except queue.Empty:
            pass
        try:
            cfg = fl.load_config()
            items = [it for it in (to_item(e, cfg) for e in envelopes) if it]
            own_wake = handle(items, pending_ids, own_wake)
            if client.is_connected() and time.time() - last_beat >= BEAT_EVERY:
                beat()
                last_beat = time.time()
        except Exception as err:  # one bad pass must not stop the listener
            watch.log(f"slack-live: {err}")


if __name__ == "__main__":
    main()
