"""Calendar source for the watcher, through the claude.ai Google Calendar connector (see connector.py).

Each poll lists the next 7 days and compares it with the last poll's snapshot:
  invite  - an invite you have not answered
  change  - a meeting that moved or whose attendees changed
  cancel  - a meeting that disappeared before it started
  prep    - a meeting with outside attendees starting within prep_lead_hours
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timedelta, timezone

import fleetlib as fl
from connector import run_calls

LIST = "mcp__claude_ai_Google_Calendar__list_events"
# A normal event counts as out of office when its title says so, for example "The user OOO".
OOO_TITLE = re.compile(
    r"\bOOO\b|\bout of (the )?office\b|\bPTO\b|\bvacation\b|\bholiday\b|\(observed\)"
    r"|\bThanksgiving\b|\bChristmas\b|\bNew Year'?s\b|\bMemorial Day\b|\bLabor Day\b"
    r"|\bIndependence Day\b|\bJuneteenth\b|\bMLK\b|\bMartin Luther King\b|\bPresidents'? Day\b",
    re.I,
)
# An out-of-office block this long makes the whole local day a day off.
DAY_OFF_HOURS = 6
STATE_FILE = fl.STATE / "calendar.json"


def load_state() -> dict:
    return json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}


def save_state(s: dict) -> None:
    STATE_FILE.write_text(json.dumps(s, indent=2))


def parse_when(w: dict) -> datetime | None:
    if not w:
        return None
    if w.get("dateTime"):
        return datetime.fromisoformat(w["dateTime"].replace("Z", "+00:00"))
    if w.get("date"):
        # All-day events start at local midnight, not UTC midnight.
        return datetime.fromisoformat(w["date"]).astimezone()
    return None


def local(dt: datetime | None) -> str:
    return dt.astimezone().strftime("%a %b %-d %-I:%M%p") if dt else "?"


def fetch(cfg: dict, log) -> dict[str, dict]:
    # Naive UTC times plus timeZone=UTC, so the server can't read them in another zone.
    start = datetime.now(timezone.utc).replace(microsecond=0, tzinfo=None)
    end = start + timedelta(days=cfg["window_days"])
    args = {
        "calendarId": cfg["calendar_id"],
        "startTime": start.isoformat(),
        "endTime": end.isoformat(),
        "timeZone": "UTC",
        "orderBy": "startTime",
        "pageSize": 10,
    }
    events: dict[str, dict] = {}
    for _, raw in run_calls([(LIST, args)], log, "calendar", paginate=True):
        data = json.loads(raw)
        for ev in data.get("events", []):
            me = next((a for a in ev.get("attendees", []) if a.get("self")), None)
            events[ev["id"]] = {
                "summary": ev.get("summary", "(no title)"),
                "type": ev.get("eventType", "DEFAULT"),
                "start": ev.get("start", {}),
                "end": ev.get("end", {}),
                "link": ev.get("htmlLink", ""),
                "organizer_self": bool((ev.get("organizer") or {}).get("self")),
                "my_response": (me or {}).get("responseStatus", "accepted"),
                "attendees": sorted(
                    a["email"]
                    for a in ev.get("attendees", [])
                    if a.get("email") and not a.get("resource") and not a.get("self")
                ),
            }
    return events


def external(attendees: list[str], internal: list[str]) -> list[str]:
    out = []
    for e in attendees:
        domain = e.rsplit("@", 1)[-1].lower()
        if domain in internal or domain.endswith("calendar.google.com"):
            continue
        out.append(e)
    return out


def horizon(cur: dict) -> datetime:
    """Latest start this poll saw. A short page run can cut the list off early, so a missing
    event that starts after this point is unknown, not cancelled (false cancels on 2026-12-04)."""
    starts = [s for s in (parse_when(ev["start"]) for ev in cur.values()) if s]
    return max(starts) if starts else datetime.now(timezone.utc)


def build_items(cur: dict, prev: dict, cfg: dict) -> list[dict]:
    now = datetime.now(timezone.utc)
    seen_until = horizon(cur)
    lead = timedelta(hours=cfg["prep_lead_hours"])
    items = []
    for eid, ev in cur.items():
        start = parse_when(ev["start"])
        if start is None or start < now or ev.get("type", "DEFAULT") != "DEFAULT":
            continue
        when = local(start)
        if ev["my_response"] == "needsAction" and not ev["organizer_self"]:
            items.append(
                {
                    "source": "calendar",
                    "kind": "invite",
                    "title": f"Unanswered invite: {ev['summary']} ({when}, {len(ev['attendees'])} other attendee(s))",
                    "url": ev["link"],
                    "key": f"cal|invite|{eid}",
                }
            )
        old = prev.get(eid)
        if old:
            moved = old["start"] != ev["start"] or old["end"] != ev["end"]
            added = sorted(set(ev["attendees"]) - set(old["attendees"]))
            removed = sorted(set(old["attendees"]) - set(ev["attendees"]))
            if moved or added or removed:
                parts = []
                if moved:
                    parts.append(f"moved from {local(parse_when(old['start']))} to {when}")
                if added:
                    parts.append("added " + ", ".join(added[:5]))
                if removed:
                    parts.append("removed " + ", ".join(removed[:5]))
                items.append(
                    {
                        "source": "calendar",
                        "kind": "change",
                        "title": f"Changed: {ev['summary']}: " + "; ".join(parts),
                        "url": ev["link"],
                        "key": f"cal|change|{eid}|{json.dumps([ev['start'], ev['end'], ev['attendees']], sort_keys=True)}",
                    }
                )
        ext = external(ev["attendees"], cfg["internal_domains"])
        if ext and ev["my_response"] != "declined" and "dateTime" in ev["start"] and start - now <= lead:
            items.append(
                {
                    "source": "calendar",
                    "kind": "prep",
                    "title": f"Prep: {ev['summary']} at {when} with {', '.join(ext[:4])}" + (" and others" if len(ext) > 4 else ""),
                    "url": ev["link"],
                    "key": f"cal|prep|{eid}|{ev['start'].get('dateTime')}",
                }
            )
    for eid, old in prev.items():
        start = parse_when(old["start"])
        # Only meetings with outside people can have prep, briefs or promises hanging on them.
        # Internal cancels closed as noise 18 of 22 times (weekly review, 2026-12-07).
        if (
            eid not in cur
            and start
            and now < start <= seen_until
            and old.get("type", "DEFAULT") == "DEFAULT"
            and external(old.get("attendees", []), cfg["internal_domains"])
        ):
            items.append(
                {
                    "source": "calendar",
                    "kind": "cancel",
                    "title": f"Cancelled or removed: {old['summary']} ({local(start)})",
                    "url": old["link"],
                    "key": f"cal|cancel|{eid}",
                }
            )
    return items


def ooo_blocks() -> list[tuple[datetime, datetime, str]]:
    out = []
    for ev in load_state().get("snapshot", {}).values():
        if ev.get("type") != "OUT_OF_OFFICE" and not OOO_TITLE.search(ev.get("summary", "")):
            continue
        start, end = parse_when(ev["start"]), parse_when(ev["end"])
        if start and end:
            out.append((start, end, ev.get("summary", "")))
    return out


def ooo_now(at: datetime | None = None) -> bool:
    """True while the user is out: an out-of-office block covers this moment, or today is a day off
    (an out-of-office block of DAY_OFF_HOURS or more touches today, such as a holiday)."""
    now = at or datetime.now(timezone.utc)
    today = now.astimezone().date()
    for start, end, _ in ooo_blocks():
        if start <= now < end:
            return True
        long_block = (end - start).total_seconds() >= DAY_OFF_HOURS * 3600
        if long_block and start.astimezone().date() <= today <= (end - timedelta(seconds=1)).astimezone().date():
            return True
    return False


def poll(log) -> list[dict]:
    cfg = fl.load_config()["calendar"]
    state = load_state()
    now = time.time()
    if state.get("last_check") and now - state["last_check"] < cfg["interval_minutes"] * 60 - 30:
        return []

    cur = fetch(cfg, log)
    prev = state.get("snapshot", {})
    items = build_items(cur, prev, cfg)

    if not state.get("last_check"):
        # First run: record what exists as already handled, so nothing floods the chief.
        added = fl.add_events(items)
        for e in added:
            fl.mark_delivered([e["id"]])
            fl.close_event(e["id"], "no_effect", "calendar baseline on first run")
        log(f"calendar: first run, {len(cur)} event(s) in window, {len(added)} baselined")
        items = []

    # Keep events past this poll's horizon, so a cut-off list does not forget them.
    seen_until = horizon(cur)
    for eid, old in prev.items():
        start = parse_when(old["start"])
        if eid not in cur and start and start > seen_until:
            cur[eid] = old
    state["snapshot"] = cur
    state["last_check"] = now
    save_state(state)
    return items
