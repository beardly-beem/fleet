"""Slack source for the watcher, through the claude.ai Slack connector (see connector.py).
"""

from __future__ import annotations

import json
import re
import time

import fleetlib as fl
from connector import run_calls

SEARCH = "mcp__claude_ai_Slack__slack_search_public_and_private"
CHANNELS = "mcp__claude_ai_Slack__slack_search_channels"
STATE_FILE = fl.STATE / "slack.json"
# The agent's own posts open with "<its name> here, <your name>'s agent." (bin/slack-post checks it).
AGENT_POST = re.compile(r"[^\n,]{1,80} here, [^\n,]{1,80}['\u2019]s agent\b")


def load_state() -> dict:
    return json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}


def save_state(s: dict) -> None:
    STATE_FILE.write_text(json.dumps(s, indent=2))


def results_text(raw: str) -> str:
    try:
        return json.loads(raw).get("results", "")
    except (json.JSONDecodeError, AttributeError):
        return raw


# ---------- parsing the connector's detailed search format ----------

FIELD_RES = {
    "chan": re.compile(r"^Channel: (?P<chan>.+?) \(ID: (?P<cid>[A-Z0-9]+)\)", re.M),
    "from": re.compile(r"^From: (?P<who>.+?) \(ID: (?P<uid>[A-Z0-9]+)\)", re.M),
    "ts": re.compile(r"^Message_ts: (?P<ts>[\d.]+)", re.M),
    "url": re.compile(r"^Permalink: \[link\]\((?P<url>[^)]+)\)", re.M),
}


def parse_messages(raw: str) -> list[dict]:
    """Parse each '### Result N of M' block on its own, so fields never mix across results."""
    msgs = []
    for block in re.split(r"^### Result \d+ of \d+\s*$", results_text(raw), flags=re.M)[1:]:
        found = {k: r.search(block) for k, r in FIELD_RES.items()}
        if not all(found.values()):
            continue
        text_part = block.split("\nText:", 1)[1] if "\nText:" in block else ""
        text_part = text_part.split("\n---", 1)[0]
        text = re.sub(r"^> ?", "", text_part.strip(), flags=re.M)
        text = re.sub(r"<@U[A-Z0-9]+\|([^>]+)>", r"@\1", text)
        msgs.append(
            {
                "channel": found["chan"]["chan"].strip(),
                "cid": found["chan"]["cid"],
                "who": re.sub(r"\s*<[^>]+>", "", found["from"]["who"]).strip(),
                "uid": found["from"]["uid"],
                "ts": found["ts"]["ts"],
                "url": found["url"]["url"].replace("\\/", "/"),
                "text": " ".join(text.split()),
            }
        )
    return msgs


CHANNEL_RE = re.compile(r"#(?P<name>[a-z0-9_-]+) \((?P<cid>C[A-Z0-9]+)\) - (?P<kind>\w+)(?P<rest>.*)")


def parse_channels(raw: str) -> list[dict]:
    out = []
    for m in CHANNEL_RE.finditer(results_text(raw)):
        if "Not Archived" not in m["rest"]:
            continue
        out.append({"name": m["name"], "cid": m["cid"]})
    return out


# ---------- channel list ----------


def refresh_channels(state: dict, log) -> list[str]:
    cfg = fl.load_config()["slack"]
    today = time.strftime("%Y-%m-%d")
    if state.get("channels_refreshed") == today and state.get("channels"):
        return state["channels"]
    calls = [
        (CHANNELS, {"query": p, "channel_types": "public_channel,private_channel", "limit": 20, "response_format": "concise"})
        for p in cfg["channel_prefixes"]
    ]
    found = set()
    for _, raw in run_calls(calls, log, "slack", paginate=True):
        for ch in parse_channels(raw):
            if ch["name"].startswith(tuple(cfg["channel_prefixes"])):
                found.add(ch["name"])
    found |= set(cfg["channels"])
    state["channels"] = sorted(found)
    state["channels_refreshed"] = today
    log(f"slack: watching {len(found)} channel(s)")
    return state["channels"]


# ---------- poll ----------


def passes_filter(channel: str, text: str, cfg: dict) -> bool:
    """slack.channel_filters maps a channel name to phrases; such a channel keeps only messages with one of them."""
    phrases = cfg.get("channel_filters", {}).get(channel.lstrip("#"))
    return not phrases or any(p.lower() in text.lower() for p in phrases)


def snippet(text: str, n: int = 160) -> str:
    return text if len(text) <= n else text[: n - 1] + "…"


def poll(log) -> list[dict]:
    cfg_all = fl.load_config()
    cfg = cfg_all["slack"]
    me = cfg["user_id"]
    state = load_state()
    now = time.time()

    # First run: start from now, so the backlog never floods the chief.
    if not state.get("last_check"):
        state["last_check"] = now
        refresh_channels(state, log)
        save_state(state)
        log("slack: first run, starting from now")
        return []

    if now - state["last_check"] < cfg["interval_minutes"] * 60 - 30:
        return []

    channels = refresh_channels(state, log)
    after = str(int(state["last_check"] - 120))
    common = {"after": after, "sort": "timestamp", "include_context": False, "response_format": "detailed", "limit": 20}
    # The user, 2026-12-02: agents' bot posts and tags of the agent.
    chloe = cfg.get("chloe_user_id", "")
    mention_queries = {f"<@{uid}>" for uid in (me, chloe) if uid}
    calls = [
        (SEARCH, {**common, "query": "*", "channel_types": "im,mpim"}),
        *[(SEARCH, {**common, "query": q, "include_bots": True}) for q in sorted(mention_queries)],
    ]
    bot_chans = set(cfg.get("bot_channels", {}).values())  # the user, 2026-12-04: e.g. an #alerts channel
    agent_chans = [c for c in channels if c.startswith("agents-") or c in bot_chans]
    other_chans = [c for c in channels if not (c.startswith("agents-") or c in bot_chans)]
    size = cfg["channels_per_search"]
    for group, bots in ((other_chans, False), (agent_chans, True)):
        for i in range(0, len(group), size):
            chunk = group[i : i + size]
            args = {**common, "query": " ".join(f"in:#{c}" for c in chunk), "channel_types": "public_channel,private_channel"}
            if bots:
                args["include_bots"] = True
            calls.append((SEARCH, args))

    # paginate=True: when a search fills its 20-result page, follow the cursor so busy windows are not cut short.
    results = run_calls(calls, log, "slack", paginate=True)

    dm_msgs, mention_msgs, chan_msgs = [], [], []
    # The user, 2026-12-02: the user's own messages are no longer ignored.
    # Their tags of the agent are mentions. The rest of what they write joins the per-channel batch as context.
    user_msgs: list[dict] = []
    for args, raw in results:
        ignore = {chloe, *cfg.get("ignore_user_ids", [])}
        msgs = [m for m in parse_messages(raw) if m["uid"] not in ignore and float(m["ts"]) >= float(after)
                and not AGENT_POST.match(m["text"]) and passes_filter(m["channel"], m["text"], cfg)]
        q = args.get("query", "")
        if q == f"<@{chloe}>":
            mention_msgs += msgs
            continue
        user_msgs += [m for m in msgs if m["uid"] == me]
        msgs = [m for m in msgs if m["uid"] != me]
        if args.get("channel_types") == "im,mpim":
            dm_msgs += msgs
        elif q in mention_queries:
            mention_msgs += msgs
        else:
            chan_msgs += msgs
    chan_msgs += user_msgs

    items: list[dict] = []
    seen_ts = set()
    for m in dm_msgs + mention_msgs:
        if m["ts"] in seen_ts:
            continue
        seen_ts.add(m["ts"])
        kind = "dm" if m in dm_msgs else "mention"
        where = "DM" if kind == "dm" else m["channel"]
        items.append(
            {
                "source": "slack",
                "kind": kind,
                "title": f"{m['who']} in {where}: {snippet(m['text'])}",
                "url": m["url"],
                "key": f"slack|{m['cid']}|{m['ts']}",
            }
        )

    by_chan: dict[str, list[dict]] = {}
    for m in chan_msgs:
        if m["ts"] not in seen_ts:
            by_chan.setdefault(m["channel"], []).append(m)
    for chan, msgs in by_chan.items():
        msgs.sort(key=lambda m: float(m["ts"]))
        people = sorted({m["who"] for m in msgs})
        detail = " | ".join(f"{m['who']}: {snippet(m['text'], 100)}" for m in msgs[-5:])
        items.append(
            {
                "source": "slack",
                "kind": "channel",
                "title": f"{len(msgs)} new message(s) in {chan} from {', '.join(people[:4])}",
                "url": msgs[-1]["url"],
                "key": f"slack|chan|{msgs[0]['cid']}|{msgs[-1]['ts']}",
                "detail": detail,
            }
        )

    state["last_check"] = now
    save_state(state)
    return items
