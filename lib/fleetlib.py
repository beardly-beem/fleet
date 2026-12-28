"""Shared state helpers for the fleet: events, promises, Rex control.

Both logs are append-only JSONL. Current state comes from replaying them.
"""

from __future__ import annotations

import fcntl
import json
import os
import secrets
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "state"
EVENTS = STATE / "events.jsonl"
PROMISES = STATE / "promises.jsonl"
CONFIG = ROOT / "config.json"
CARDS = ROOT / "out" / "cards"
BOARD_STATE = STATE / "board.json"

DRAFT_KINDS = {
    # kind: required fields (besides body)
    "slack": ("channel_id",),
    "email_new": ("to", "subject"),
    "email_reply": ("thread_id",),
    "github": ("repo", "pr"),
    "text": (),
}

DISPOSITIONS = (
    "card",
    "brief",
    "promise",
    "delegated",
    "fyi",
    "social",
    "no_effect",
)


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(ts: str) -> datetime:
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def load_config() -> dict:
    cfg = json.loads(CONFIG.read_text())
    # Keys the guard and the send path rely on live in config.guard.json, which the chief cannot edit.
    guard = CONFIG.with_name("config.guard.json")
    if guard.exists():
        for k, v in json.loads(guard.read_text()).items():
            cfg[k] = {**cfg[k], **v} if isinstance(v, dict) and isinstance(cfg.get(k), dict) else v
    return cfg


def _append(path: Path, records: list[dict]) -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        for r in records:
            f.write(json.dumps(r, sort_keys=True) + "\n")
        f.flush()
        os.fsync(f.fileno())


def _read(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if line:
            out.append(json.loads(line))
    return out


# ---------- events ----------


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(3)}"


def event_state() -> dict[str, dict]:
    """Replay the event log into {id: event} with close and delivery info merged."""
    events: dict[str, dict] = {}
    for r in _read(EVENTS):
        t = r.get("type")
        if t == "event":
            events[r["id"]] = {**r, "closed": None, "delivered_at": None}
        elif t == "close" and r["id"] in events:
            events[r["id"]]["closed"] = r
        elif t == "delivered":
            for eid in r["ids"]:
                if eid in events and events[eid]["delivered_at"] is None:
                    events[eid]["delivered_at"] = r["at"]
    return events


def seen_keys() -> set[str]:
    return {e["key"] for e in event_state().values() if e.get("key")}


def add_events(items: list[dict]) -> list[dict]:
    """items: dicts with source, kind, title, url, key (dedupe key), optional detail."""
    known = seen_keys()
    fresh = []
    for it in items:
        if it.get("key") and it["key"] in known:
            continue
        rec = {
            "type": "event",
            "id": new_id("ev"),
            "at": now(),
            "source": it["source"],
            "kind": it["kind"],
            "title": it["title"],
            "url": it.get("url", ""),
            "key": it.get("key", ""),
            "detail": it.get("detail", ""),
        }
        fresh.append(rec)
        if rec["key"]:
            known.add(rec["key"])
    if fresh:
        _append(EVENTS, fresh)
    return fresh


def mark_delivered(ids: list[str]) -> None:
    if ids:
        _append(EVENTS, [{"type": "delivered", "ids": ids, "at": now()}])


def close_event(eid: str, disposition: str, note: str) -> None:
    if disposition not in DISPOSITIONS:
        raise ValueError(f"disposition must be one of {', '.join(DISPOSITIONS)}")
    if not note.strip():
        raise ValueError("a note is required")
    ev = event_state().get(eid)
    if ev is None:
        raise KeyError(f"no event {eid}")
    if ev["closed"]:
        raise ValueError(f"{eid} is already closed ({ev['closed']['disposition']})")
    if disposition == "card":
        path = CARDS / f"{eid}.json"
        if not path.exists():
            raise ValueError(f"write out/cards/{eid}.json before closing as card")
        errors = validate_card(path)
        if errors:
            raise ValueError(f"out/cards/{eid}.json is not a valid card: " + "; ".join(errors))
    _append(EVENTS, [{"type": "close", "id": eid, "disposition": disposition, "note": note, "at": now()}])


def open_events(delivered_only: bool = False) -> list[dict]:
    evs = [e for e in event_state().values() if not e["closed"]]
    if delivered_only:
        evs = [e for e in evs if e["delivered_at"]]
    return sorted(evs, key=lambda e: e["at"])


# ---------- promises ----------


def promise_state() -> dict[str, dict]:
    ps: dict[str, dict] = {}
    for r in _read(PROMISES):
        if r["type"] == "promise":
            ps[r["id"]] = {**r, "done": None}
        elif r["type"] == "done" and r["id"] in ps:
            ps[r["id"]]["done"] = r
    return ps


def add_promise(what: str, due: str, for_whom: str) -> dict:
    due_dt = datetime.strptime(due, "%Y-%m-%dT%H:%M").astimezone(timezone.utc)
    rec = {
        "type": "promise",
        "id": new_id("pr"),
        "at": now(),
        "what": what,
        "due": due_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "for": for_whom,
    }
    _append(PROMISES, [rec])
    return rec


def finish_promise(pid: str, note: str) -> None:
    p = promise_state().get(pid)
    if p is None:
        raise KeyError(f"no promise {pid}")
    if p["done"]:
        raise ValueError(f"{pid} is already done")
    _append(PROMISES, [{"type": "done", "id": pid, "note": note, "at": now()}])


def open_promises() -> list[dict]:
    return sorted((p for p in promise_state().values() if not p["done"]), key=lambda p: p["due"])


# ---------- Rex ----------


def rex_bin() -> str:
    return load_config()["rex_bin"]


def rex(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run([rex_bin(), *args], capture_output=True, text=True, check=check)


def rex_json(*args: str):
    r = rex(*args, "--json", check=False)
    if r.returncode != 0:
        return None
    return json.loads(r.stdout)


# Two chief sessions share the Rex session. "events" gets every wake-up from the watcher,
# the board and scheduled jobs, and is the only one the Stop hook gates. "chat" is the user's
# conversation pane; nothing is typed into it automatically. Callers default to "events".
CHIEF_SESSIONS = STATE / "chief_sessions.json"
ROLE_NOTES = {
    "events": (
        "You are the events session of the chief of staff. The watcher, the board and scheduled jobs "
        "deliver wake-ups to this window. Handle and close every delivered event. The user talks to the "
        "chief in a separate chat window."
    ),
    "chat": (
        "You are the user's chat window for the chief of staff. Wake-ups, board events and scheduled jobs "
        "go to the separate events session, not here. Do not pick up open events on your own. If the user "
        "asks you to handle one, handle it and close it with bin/events close."
    ),
}


def window_label(role: str = "events") -> str:
    cfg = load_config()
    if role == "events":
        return cfg.get("events_window", "chief-events")
    if role == "chat":
        return cfg["chief_window"]
    raise ValueError(f"unknown chief role {role!r}")


def chief_window(role: str = "events") -> str | None:
    """Return the window ID for this chief role, or None if the session or window is gone."""
    cfg = load_config()
    data = rex_json("window", "ls", "-s", cfg["rex_session"])
    if not data:
        return None
    label = window_label(role)
    for w in data.get("windows", []):
        if w.get("label") == label:
            return w["window_id"]
    return None


def _projects_dir() -> Path:
    encoded = "".join(c if c.isalnum() else "-" for c in str(ROOT))
    return Path.home() / ".claude" / "projects" / encoded


def _saved_sessions() -> dict:
    try:
        return json.loads(CHIEF_SESSIONS.read_text())
    except (OSError, ValueError):
        return {}


def _named_session(name: str, scan: int = 30) -> str | None:
    """Newest saved conversation in this folder whose current name (--name or /rename) is `name`."""
    import re

    folder = _projects_dir()
    if not folder.is_dir():
        return None
    files = sorted(folder.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)[:scan]
    for p in files:
        try:
            titles = re.findall(rb'"customTitle":("(?:[^"\\]|\\.)*")', p.read_bytes())
        except OSError:
            continue
        if titles and json.loads(titles[-1]) == name:
            return p.stem
    return None


def resume_id(role: str) -> str | None:
    """The conversation to resume for this role, or None to start a new one."""
    sid = _saved_sessions().get(role)
    if sid and (_projects_dir() / f"{sid}.jsonl").exists():
        return sid
    if role == "chat":
        # The user's pane from before the split was started without a saved id. Find it by its name.
        return _named_session(window_label("chat"))
    return None


def chief_command(fresh: bool, role: str = "events") -> list[str]:
    """The launch command for one chief role. Saves the session id it will use."""
    import uuid

    cfg = load_config()
    label = window_label(role)
    cmd = [
        "env",
        "FLEET_ROLE=chief",
        f"FLEET_SESSION={role}",
        cfg["claude_bin"],
        "--agent",
        "chief-of-staff",
        "--name",
        label,
        "--permission-mode",
        cfg["chief_permission_mode"],
        "--remote-control",
        label,
        "--append-system-prompt",
        ROLE_NOTES[role],
    ]
    sid = None if fresh else resume_id(role)
    if sid:
        cmd += ["--resume", sid]
    else:
        sid = str(uuid.uuid4())
        cmd += ["--session-id", sid]
    saved = _saved_sessions()
    saved[role] = sid
    STATE.mkdir(parents=True, exist_ok=True)
    CHIEF_SESSIONS.write_text(json.dumps(saved, indent=2))
    return cmd


def has_prior_session() -> bool:
    folder = _projects_dir()
    return folder.is_dir() and any(folder.glob("*.jsonl"))


def start_chief(fresh: bool, role: str = "events") -> str:
    """Start one chief role in Rex. Creates the session if needed. Returns a short status."""
    cfg = load_config()
    label = window_label(role)
    cmd = chief_command(fresh, role)
    sessions = rex_json("ls") or {"sessions": []}
    has_session = any(s.get("label") == cfg["rex_session"] for s in sessions["sessions"])
    if not has_session:
        rex("new", cfg["rex_session"], "-c", str(ROOT), "--window", label, "--", *cmd)
        status = f"created session and {label}"
    else:
        rex("window", "new", "-s", cfg["rex_session"], label, "-c", str(ROOT), "--focus=false", "--", *cmd)
        status = f"started {label} window"
    # Give Claude Code time to boot before anything types into the pane.
    time.sleep(cfg.get("startup_wait_seconds", 20))
    return status


def stop_chief(role: str = "events") -> None:
    """Ask Claude to exit cleanly, then close the window if it is still there."""
    cfg = load_config()
    wid = chief_window(role)
    if not wid:
        return
    rex("send-key", "-s", cfg["rex_session"], "-w", wid, "ctrl+c", check=False)
    rex("send-key", "-s", cfg["rex_session"], "-w", wid, "ctrl+c", check=False)
    for _ in range(20):
        time.sleep(0.5)
        if not chief_window(role):
            return
    rex("window", "close", "-s", cfg["rex_session"], wid, check=False)


BUSY_MARKERS = ("esc to interrupt", "to see subagents", "/tasks to see")


def chief_busy(role: str = "events") -> bool:
    """True while that chief is mid-turn or has subagents running, judged from its pane's footer."""
    cfg = load_config()
    wid = chief_window(role)
    if not wid:
        return False
    r = rex("capture", "-s", cfg["rex_session"], "-w", wid, "--trim", check=False)
    tail = "\n".join(r.stdout.splitlines()[-12:]).lower()
    return any(m in tail for m in BUSY_MARKERS)


def wait_until_idle(max_seconds: int = 900, poll: int = 20, role: str = "events") -> bool:
    """Wait for that chief to finish its turn and subagents. True if idle, False if it never got there."""
    waited = 0
    while chief_busy(role):
        if waited >= max_seconds:
            return False
        time.sleep(poll)
        waited += poll
    return True


def wake_chief(text: str, role: str = "events") -> bool:
    """Type a wake-up into the events window (never the user's chat pane unless role="chat")."""
    cfg = load_config()
    wid = chief_window(role)
    if not wid:
        return False
    flat = " ".join(text.split())
    rex("send", "-s", cfg["rex_session"], "-w", wid, flat)
    rex("send-key", "-s", cfg["rex_session"], "-w", wid, "enter")
    return True


def interrupt_chat() -> bool:
    """Press Esc once in the user's chat pane, as he would to stop Chloe's turn. Only the chat
    pane: the events pane may be in the middle of other work. False when it is not open."""
    cfg = load_config()
    wid = chief_window("chat")
    if not wid:
        return False
    rex("send-key", "-s", cfg["rex_session"], "-w", wid, "escape")
    return True


def die(msg: str, code: int = 1) -> None:
    print(msg, file=sys.stderr)
    sys.exit(code)


# ---------- cards ----------


def _draft_errors(draft, where: str) -> list[str]:
    """Problems with one draft object. `where` names it in the messages."""
    if not isinstance(draft, dict):
        return [f"'{where}' must be an object"]
    errors = []
    kind = draft.get("kind")
    if kind not in DRAFT_KINDS:
        errors.append(f"{where}.kind must be one of {', '.join(DRAFT_KINDS)}")
    else:
        for fld in DRAFT_KINDS[kind]:
            if not draft.get(fld):
                errors.append(f"{where}.{fld} is required for {kind}")
    if not isinstance(draft.get("body"), str) or not draft["body"].strip():
        errors.append(f"{where}.body is required")
    if kind == "email_new" and not isinstance(draft.get("to"), list):
        errors.append(f"{where}.to must be a list of email addresses")
    return errors


def validate_card(path: Path) -> list[str]:
    """Return problems with a card file. An empty list means it is valid."""
    try:
        card = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as err:
        return [f"not valid JSON ({err})"]
    errors = []
    for key in ("title", "source", "background", "found", "recommendation"):
        if not isinstance(card.get(key), str) or not card[key].strip():
            errors.append(f"missing text field '{key}'")
    choices = card.get("choices")
    if choices is not None:
        if (
            not isinstance(choices, list)
            or not 1 <= len(choices) <= 4
            or not all(isinstance(c, str) and c.strip() and len(c) <= 60 for c in choices)
            or len(set(choices)) != len(choices)
        ):
            errors.append("'choices' must be a list of 1 to 4 different short answers (60 characters at most)")
    draft = card.get("draft")
    if draft is not None:
        errors += _draft_errors(draft, "draft")
    drafts = card.get("drafts")
    if drafts is not None:
        if draft is not None:
            errors.append("use 'draft' or 'drafts', not both")
        if not isinstance(drafts, list) or not 1 <= len(drafts) <= 20:
            errors.append("'drafts' must be a list of 1 to 20 drafts")
        else:
            for i, d in enumerate(drafts):
                errors += _draft_errors(d, f"drafts[{i}]")
                if isinstance(d, dict) and d.get("kind") == "text":
                    errors.append(f"drafts[{i}]: text drafts cannot go in 'drafts' (nothing to send)")
    return errors


def load_board_state() -> dict:
    return json.loads(BOARD_STATE.read_text()) if BOARD_STATE.exists() else {"cards": {}}


def card_statuses() -> dict[str, str]:
    """{card_id: status} as the board sees it (open, snoozed, sending, sent, done, dismissed, failed)."""
    state = load_board_state()["cards"]
    out = {}
    now_ts = now()
    for path in sorted(CARDS.glob("*.json")) + sorted(CARDS.glob("*.md")):
        cid = path.stem
        s = state.get(cid, {})
        status = s.get("status", "open")
        if status == "open" and s.get("snooze_until") and s["snooze_until"] > now_ts:
            status = "snoozed"
        out[cid] = status
    return out


# ---------- Rex windows (used by the task dispatcher) ----------


def rex_window(label: str) -> str | None:
    """Return the ID of the window with this label in the fleet session, or None."""
    data = rex_json("window", "ls", "-s", load_config()["rex_session"])
    for w in (data or {}).get("windows", []):
        if w.get("label") == label:
            return w["window_id"]
    return None


# ---------- Linear (read-only, plain API) ----------


def op_secret(ref: str) -> str | None:
    """Read one secret from the fleet 1Password vault with the read-only service account.
    The service account token is Keychain item fleet-1password. Returns None on any failure."""
    # Through bin/fleet-secret (1Password SDK), so macOS never asks about the 1Password app's data.
    try:
        r = subprocess.run([str(ROOT / "bin" / "fleet-secret"), ref], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None


def linear_key() -> str | None:
    if os.environ.get("LINEAR_API_KEY"):
        return os.environ["LINEAR_API_KEY"]
    v = op_secret("op://Shared with Chloe/Chloe Keys/linear")
    if v:
        return v
    service = load_config().get("linear_keychain_service", "fleet-linear")
    r = subprocess.run(["security", "find-generic-password", "-s", service, "-w"], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None


def linear_graphql(query: str, variables: dict | None = None) -> dict:
    import urllib.request

    token = linear_key()
    if not token:
        raise RuntimeError("no Linear API key (env LINEAR_API_KEY or keychain)")
    req = urllib.request.Request(
        "https://api.linear.app/graphql",
        data=json.dumps({"query": query, "variables": variables or {}}).encode(),
        headers={"Content-Type": "application/json", "Authorization": token},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        body = json.loads(resp.read())
    if body.get("errors"):
        raise RuntimeError(f"linear: {body['errors'][0].get('message')}")
    return body["data"]
