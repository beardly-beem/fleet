#!/usr/bin/env python3
"""Local board for the chief of staff's cards.

Serves board/index.html and a small JSON API on 127.0.0.1 only. The chief owns
card content (out/cards/<id>.json). The board owns card status, the user's draft
edits and the action log (state/board.json), so neither overwrites the other.

Send is the user's approval: the board makes one connector call that sends exactly
the draft shown, then records what was actually sent.

Every write needs the per-start token embedded in the page, and the Host header
must be this server's own address. Other websites can't trigger a send. The token is
also written to state/board-token (readable by the user's account only) for the Mac app.

Signed approvals: on the loopback listener, sends and the choices in SIGNED_CHOICES may carry
a signature from the Mac app's Touch ID key (board_approval_key in the config). A signed
request must be under 60 seconds old, use a fresh nonce, and name the draft hash it showed.
board_approval_mode "verify" (the default) still accepts unsigned requests, "enforce" refuses
them. The remote (phone) listener never checks signatures, so the phone keeps working.
"""

from __future__ import annotations

import base64
import fcntl
import mimetypes
from urllib.parse import parse_qs, urlparse
import hashlib
import ipaddress
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "lib"))
sys.path.insert(0, str(ROOT / "watcher"))
import fleetlib as fl  # noqa: E402
from connector import call_once  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))  # projects patch: board/projects.py
import projects as project_summary  # noqa: E402  projects patch

TOKEN = secrets.token_urlsafe(24)
PORT = fl.load_config().get("board_port", 4317)
ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"} | set(fl.load_config().get("board_extra_hosts", []))
INDEX = Path(__file__).resolve().parent / "index.html"
SLACK_SEND = "mcp__claude_ai_Slack__slack_send_message"
# Choices on a card with a "task" field that the board turns into bin/tasks actions.
TASK_ACTIONS = {"Approve plan": "approve", "Push and open draft PR": "push", "Cancel": "cancel"}
# The user, 2026-11-30: one click runs a patch the card names (sha256-pinned), or force-pushes a task onto their PR.
PATCH_CHOICE = "Apply patch"
PUSH_ONTO_CHOICE = "Force-push onto my PR"
# Signed approvals (touchid patch): what the Mac app signs, and how the server checks it.
API_VERSION = 1
SIGNED_CHOICES = ["Approve plan", "Push and open draft PR", PUSH_ONTO_CHOICE, PATCH_CHOICE]
APPROVAL_VERSION = "board-approval/1"
APPROVAL_MAX_AGE = 60
TOKEN_FILE = fl.STATE / "board-token"
OPENSSL = "/usr/bin/openssl"


def run_patch(card: dict) -> str:
    rel = str(card.get("patch") or "")
    if not re.fullmatch(r"out/patches/[A-Za-z0-9_.-]+\.py", rel):
        raise ValueError("this card has no patch under out/patches")
    p = ROOT / rel
    if not p.is_file():
        raise ValueError(f"{rel} is missing")
    if hashlib.sha256(p.read_bytes()).hexdigest() != str(card.get("patch_sha256", "")):
        raise ValueError(f"{rel} changed since the card was written. Ask the agent to check it and update the card.")
    args = [str(a) for a in (card.get("patch_args") or [])]
    if any(not re.fullmatch(r"[^\x00-\x1f`$]{1,200}", a) for a in args):
        raise ValueError("patch_args has an unsafe value")
    r = subprocess.run([sys.executable, str(p), *args], capture_output=True, text=True, timeout=600, cwd=str(ROOT))
    out = ((r.stdout or "") + (r.stderr or "")).strip()
    logs = ROOT / "out" / "patches" / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    (logs / f"{p.stem}-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.log").write_text(f"exit {r.returncode}\n{out}\n")
    if r.returncode != 0:
        raise ValueError(f"{rel} failed (exit {r.returncode}): {out[-600:]}")
    return f" The board ran {rel}: {out[-400:]}"
# Email goes through Superhuman (the user's work mailbox, config mail.account). The Gmail connector is a different account.
SH_DRAFT = "mcp__claude_ai_Superhuman_Mail__create_or_update_draft"
SH_SEND = "mcp__claude_ai_Superhuman_Mail__send_draft"
_send_lock = threading.Lock()
MAX_REPLY = 20_000
# The user, 2026-12-01: attachments and chat.
UPLOADS = ROOT / "out" / "board" / "uploads"
CHAT_LOG = ROOT / "out" / "board" / "chat.jsonl"
MAX_BODY = 70_000_000
MAX_FILE = 10_000_000
MAX_FILES = 6
UPLOAD_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic", ".pdf", ".txt", ".md", ".csv", ".json",
              ".log", ".xlsx", ".xls", ".docx", ".pptx"}


def save_files(folder: str, files) -> list[str]:
    """Save uploaded files under out/board/uploads/<folder>/ and return their paths."""
    if not files:
        return []
    if not isinstance(files, list) or len(files) > MAX_FILES:
        raise ValueError(f"attach at most {MAX_FILES} files")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", folder):
        raise ValueError("bad upload folder")
    out = []
    for f in files:
        name = re.sub(r"[^A-Za-z0-9._-]+", "-", str((f or {}).get("name") or "file")).strip("-.")[-80:] or "file"
        ext = Path(name).suffix.lower()
        if ext not in UPLOAD_EXT:
            raise ValueError(f"{name}: that file type is not allowed")
        try:
            data = base64.b64decode(str(f.get("data", "")), validate=True)
        except (ValueError, TypeError) as err:
            raise ValueError(f"{name}: could not read the file") from err
        if not data or len(data) > MAX_FILE:
            raise ValueError(f"{name}: files must be under {MAX_FILE // 1_000_000} MB")
        d = UPLOADS / folder
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"{datetime.now(timezone.utc):%Y%m%dT%H%M%S}-{secrets.token_hex(3)}-{name}"
        p.write_bytes(data)
        out.append(str(p))
    return out


def chat_append(rec: dict) -> dict:
    CHAT_LOG.parent.mkdir(parents=True, exist_ok=True)
    with CHAT_LOG.open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.write(json.dumps(rec) + "\n")
    return rec


def chat_read(limit: int = 200) -> list[dict]:
    try:
        lines = CHAT_LOG.read_text().splitlines()
    except OSError:
        return []
    out = []
    for line in lines[-limit:]:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def do_chat(body: dict) -> dict:
    text = str(body.get("text", "")).strip()
    if len(text) > MAX_REPLY:
        raise ValueError(f"message is too long ({len(text)} characters, the limit is {MAX_REPLY})")
    saved = save_files("chat", body.get("files"))
    if not text and not saved:
        raise ValueError("empty message")
    rec = chat_append({"id": secrets.token_hex(6), "at": fl.now(), "from": "user", "text": text, "files": saved})
    note = " ".join(text.split())
    att = (" Attachments (open with the Read tool): " + " ".join(saved)) if saved else ""
    woke = fl.wake_chief(
        f"[board chat] the user wrote in the board chat: {note}{att} "
        f"(Answer them on the board with: python3 {ROOT}/out/board/chat_reply.py \"<reply>\")",
        role="chat",
    )
    return {"ok": True, "message": rec, "delivered": woke}


# Stop patch: the Stop button in the chat and on a card's queued note.
STOP_REPEAT_S = 3.0
_stop_lock = threading.Lock()
_last_stop: list[float | None] = [None]  # monotonic time of the last Esc, None before the first


class AlreadyDelivered(Exception):
    """The note is with the agent already, so it can no longer be cancelled."""


def do_chat_stop() -> dict:
    """One Esc to the chat pane, never the events pane. A repeat within STOP_REPEAT_S seconds
    is ignored, so a double press cannot open Claude Code's rewind menu."""
    with _stop_lock:
        t = time.monotonic()
        if _last_stop[0] is not None and t - _last_stop[0] < STOP_REPEAT_S:
            return {"ok": True, "stopped": False, "repeat": True}
        _last_stop[0] = t
    stopped = fl.interrupt_chat()
    log("chat stop: Esc sent to the chat pane" if stopped else "chat stop: no chat pane open")
    return {"ok": True, "stopped": stopped}


def cancel_reply(cid: str) -> dict:
    """Close the user's open notes on a card that the chief has not been given yet."""
    notes = [e for e in fl.open_events()
             if e["source"] == "board" and e["kind"] == "reply" and e["key"].split("|")[2] == cid]
    if not notes:
        raise LookupError(f"no open note on card {cid}")
    if any(e["delivered_at"] for e in notes):
        raise AlreadyDelivered("The agent already has this note, so it cannot be cancelled")
    for e in notes:
        fl.close_event(e["id"], "no_effect", "The user cancelled this note on the board before the agent had it.")
    with board_state() as st:
        add_log(entry(st, cid), "The user cancelled a note before the agent had it")
    log(f"cancelled {len(notes)} queued note(s) on card {cid}")
    return {"ok": True, "cancelled": len(notes)}


def log(msg: str) -> None:
    print(f"{fl.now()} board: {msg}", flush=True)


# ---------- board state ----------


@contextmanager
def board_state():
    """Read-modify-write state/board.json under an exclusive lock."""
    fl.STATE.mkdir(parents=True, exist_ok=True)
    with open(fl.STATE / "board.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = fl.load_board_state()
        yield state
        tmp = fl.BOARD_STATE.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2))
        tmp.replace(fl.BOARD_STATE)


def entry(state: dict, cid: str) -> dict:
    return state["cards"].setdefault(cid, {"status": "open", "log": []})


def add_log(e: dict, what: str) -> None:
    e.setdefault("log", []).append({"at": fl.now(), "what": what})


# ---------- cards ----------


def draft_fingerprint(draft: dict | None) -> str:
    """The draft as the agent wrote it, without the board's display fields. The user's saved edits
    record it, so a later rewrite of the draft by the agent is told apart from the one they edited."""
    keep = {k: v for k, v in (draft or {}).items() if k not in DRAFT_STATE_FIELDS}
    return hashlib.sha256(json.dumps(keep, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def edits_hold(base: str | None, draft: dict | None) -> bool:
    """The user's saved edits still apply: they were made on this version of the draft. Edits saved
    before bases were recorded have none and keep applying."""
    return base is None or base == draft_fingerprint(draft)


def effective_draft(card: dict, e: dict) -> dict | None:
    """The card's draft with the user's saved edits, unless the agent rewrote the draft since they saved:
    then the new draft wins, so the board never shows or sends their edit of the old one."""
    draft = card.get("draft")
    if not draft:
        return None
    merged = dict(draft)
    if edits_hold(e.get("edits_base"), draft):
        merged.update(e.get("edits", {}))
    return merged


def effective_drafts(card: dict, e: dict) -> list[dict] | None:
    """A multi-draft card's drafts with the user's edits and each item's send status merged in."""
    drafts = card.get("drafts")
    if not isinstance(drafts, list):
        return None
    edits = e.get("item_edits", {})
    bases = e.get("item_edits_base", {})
    items = e.get("items", {})
    out = []
    for i, d in enumerate(drafts):
        if not isinstance(d, dict):
            continue
        held = str(i) in edits and edits_hold(bases.get(str(i)), d)
        merged = {**d, **(edits[str(i)] if held else {})}
        st = items.get(str(i), {})
        merged["status"] = st.get("status", "open")
        merged["url"] = st.get("url", "")
        merged["error"] = st.get("error", "")
        merged["edited"] = held
        out.append(merged)
    return out


# Fields the board adds to a draft for display. They are not part of what gets sent.
DRAFT_STATE_FIELDS = ("status", "url", "error", "edited", "label", "draft_sha256")


def draft_sha256(draft: dict) -> str:
    """Hash of the draft as it would be sent. The Mac app echoes it to prove what the user saw."""
    content = {k: v for k, v in draft.items() if k not in DRAFT_STATE_FIELDS}
    return hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def with_hash(draft: dict | None) -> dict | None:
    return None if draft is None else {**draft, "draft_sha256": draft_sha256(draft)}


def with_hashes(drafts: list | None) -> list | None:
    return None if drafts is None else [with_hash(d) for d in drafts]


class Refused(Exception):
    """A request the approval checks turned down. Nothing was sent or changed."""

    def __init__(self, status: int, reason: str, message: str):
        super().__init__(message)
        self.status, self.reason = status, reason


def check_draft_hash(draft: dict, expected) -> None:
    if expected is not None and expected != draft_sha256(draft):
        raise Refused(409, "draft_changed", "The draft changed since you saw it. Nothing was sent.")


def load_card(cid: str) -> dict | None:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", cid):
        return None
    jpath = fl.CARDS / f"{cid}.json"
    mpath = fl.CARDS / f"{cid}.md"
    if jpath.exists():
        card = json.loads(jpath.read_text())
        card["created"] = card.get("created") or first_seen(cid, jpath)
        card["invalid"] = fl.validate_card(jpath)
        card["updated"] = _mtime(jpath)
        return card
    if mpath.exists():
        text = mpath.read_text()
        title = next((l[2:].strip() for l in text.splitlines() if l.startswith("# ")), cid)
        return {"title": title, "source": "card", "legacy_markdown": text, "created": first_seen(cid, mpath), "draft": None}
    return None


def _mtime(p: Path) -> str:
    return datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# First time the board saw each card. Cards sort by this, so a chief rewrite of a card file
# (which changes its modified time) never moves it. Board-owned, like state/board.json.
CARD_SEEN = fl.STATE / "card_seen.json"
_seen_lock = threading.Lock()
_seen: dict | None = None


def first_seen(cid: str, path: Path) -> str:
    global _seen
    with _seen_lock:
        if _seen is None:
            try:
                _seen = json.loads(CARD_SEEN.read_text())
            except (OSError, ValueError):
                _seen = {}
        if cid not in _seen:
            st = path.stat()
            born = min(getattr(st, "st_birthtime", st.st_mtime), st.st_mtime)
            _seen[cid] = datetime.fromtimestamp(born, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            fl.STATE.mkdir(parents=True, exist_ok=True)
            tmp = CARD_SEEN.with_suffix(".tmp")
            tmp.write_text(json.dumps(_seen, indent=1, sort_keys=True))
            tmp.replace(CARD_SEEN)
        return _seen[cid]


def all_cards() -> list[dict]:
    state = fl.load_board_state()["cards"]
    now = fl.now()
    out = []
    ids = {p.stem for p in fl.CARDS.glob("*.json")} | {p.stem for p in fl.CARDS.glob("*.md")}
    for cid in ids:
        card = load_card(cid)
        if card is None:
            continue
        e = state.get(cid, {"status": "open", "log": []})
        status = e.get("status", "open")
        if status == "open" and e.get("snooze_until") and e["snooze_until"] > now:
            status = "snoozed"
        out.append(
            {
                **card,
                "id": cid,
                "status": status,
                "snooze_until": e.get("snooze_until"),
                "draft": with_hash(effective_draft(card, e)),
                "drafts": with_hashes(effective_drafts(card, e)),
                "edited": bool(e.get("edits")) and edits_hold(e.get("edits_base"), card.get("draft")),
                "log": e.get("log", []),
                "closed_at": e.get("closed_at"),
                "choice": e.get("choice"),
            }
        )
    out.sort(key=lambda c: (c["created"], c["id"]), reverse=True)
    return out


def open_replies() -> dict[str, bool]:
    """Cards whose note is not handled yet: {card id: the agent has it}."""
    out: dict[str, bool] = {}
    for e in fl.open_events():
        if e["source"] == "board" and e["kind"] == "reply":
            cid = e["key"].split("|")[2]
            out[cid] = out.get(cid, False) or bool(e["delivered_at"])
    return out


# ---------- actions ----------


def to_html(text: str) -> str:
    """Plain text to the simple HTML Superhuman's draft body expects, keeping the exact words."""
    import html as _html

    paras = [p for p in text.strip().split("\n\n")]
    return "".join("<p>" + _html.escape(p, quote=False).replace("\n", "<br>") + "</p>" for p in paras)


def find_key(obj, key):
    if isinstance(obj, dict):
        if key in obj and isinstance(obj[key], str):
            return obj[key]
        for v in obj.values():
            found = find_key(v, key)
            if found:
                return found
    if isinstance(obj, list):
        for v in obj:
            found = find_key(v, key)
            if found:
                return found
    return None


def first_url(text: str) -> str:
    return next(iter(re.findall(r"https?://[^\s\"'<>)\]]+", text.replace("\\/", "/"))), "")


def perform_send(draft: dict) -> dict:
    """Send one draft. Returns {ok, url, args_matched, result, err, steps}."""
    kind = draft["kind"]
    body = draft["body"]
    if kind == "slack":
        args = {"channel_id": draft["channel_id"], "message": body}
        if draft.get("thread_ts"):
            args["thread_ts"] = draft["thread_ts"]
        res = call_once(SLACK_SEND, args)
        if not res["results"]:
            return {"ok": False, "err": res["err"], "steps": ["slack send failed"]}
        text = res["results"][0]
        return {
            "ok": True, "url": first_url(text), "result": text[:500],
            "args_matched": res["sent_args"] is None or res["sent_args"] == args, "steps": ["slack sent"],
            "cost": res["cost"] or 0,
        }

    if kind in ("email_new", "email_reply"):
        if kind == "email_new":
            args = {"type": "new", "to": draft["to"], "subject": draft["subject"], "body": to_html(body)}
            if draft.get("cc"):
                args["cc"] = draft["cc"]
            if draft.get("bcc"):
                args["bcc"] = draft["bcc"]
        else:
            args = {"type": "reply_all" if draft.get("reply_all") else "reply", "thread_id": draft["thread_id"], "body": to_html(body)}
            if draft.get("message_id"):
                args["message_id"] = draft["message_id"]
            if draft.get("to"):
                args["to"] = draft["to"]
            if draft.get("cc"):
                args["cc"] = draft["cc"]
            if draft.get("bcc"):
                args["bcc"] = draft["bcc"]
        SELF_ADDRS = {a for a in [str(fl.load_config().get("mail", {}).get("account", "")).strip().lower()] if a}
        if any(str(a).strip().lower() in SELF_ADDRS for a in (args.get("to") or [])):
            return {"ok": False, "err": "To names the user, not sent. Put the recipients in the card's To.", "steps": ["refused: To is the user"]}
        made = call_once(SH_DRAFT, args)
        if not made["results"]:
            return {"ok": False, "err": f"could not create the Superhuman draft: {made['err']}", "steps": ["draft failed"]}
        try:
            draft_id = find_key(json.loads(made["results"][0]), "draft_id")
        except json.JSONDecodeError:
            draft_id = (re.findall(r'"draft_id"\s*:\s*"([^"]+)"', made["results"][0]) or [None])[0]
        if not draft_id:
            return {"ok": False, "err": "Superhuman made no draft_id: " + made["results"][0][:200], "steps": ["draft failed"]}
        try:
            made_json = json.loads(made["results"][0])
        except json.JSONDecodeError:
            made_json = None
        def _to_list(o):
            if isinstance(o, dict):
                if isinstance(o.get("to"), list):
                    return o["to"]
                for v in o.values():
                    r = _to_list(v)
                    if r is not None:
                        return r
            if isinstance(o, list):
                for v in o:
                    r = _to_list(v)
                    if r is not None:
                        return r
            return None
        made_to = _to_list(made_json) or []
        made_to_text = json.dumps(made_to).lower()
        if any(a in made_to_text for a in SELF_ADDRS):
            return {"ok": False, "err": f"Superhuman addressed draft {draft_id} To the user, not sent (draft left in Superhuman)", "steps": [f"draft {draft_id} made", "refused: To is the user"]}
        matched = made["sent_args"] is None or made["sent_args"] == args
        if not matched:
            # Never send a draft whose words differ from what the user approved.
            return {"ok": False, "err": f"draft text differed from the card, not sent (draft {draft_id} left in Superhuman)", "steps": [f"draft {draft_id} made, mismatch"]}
        sent = call_once(SH_SEND, {"draft_id": draft_id})
        if not sent["results"]:
            return {"ok": False, "err": f"draft {draft_id} saved in Superhuman but send failed: {sent['err']}", "steps": [f"draft {draft_id} made", "send failed"]}
        text = sent["results"][0]
        return {
            "ok": True, "url": first_url(text), "result": text[:500], "args_matched": True,
            "steps": [f"draft {draft_id} made", "sent with Superhuman's 1-minute undo window"],
            "cost": (made["cost"] or 0) + (sent["cost"] or 0),
        }

    if kind == "github":
        # One comment on a GitHub PR. With reply_to (a review comment id) it replies in that
        # review thread. Without it, it posts on the PR conversation. The user's Send click is the approval.
        repo, pr = draft["repo"], int(draft["pr"])
        org = fl.load_config().get("github", {}).get("org", "")
        if not org or not re.fullmatch(re.escape(org) + r"/[A-Za-z0-9_.-]+", repo):
            return {"ok": False, "err": f"repo {repo!r} is not in the config github.org ({org or 'unset'})", "steps": ["github refused"]}
        extra: list[str] = []
        if draft.get("reply_to"):
            path = f"repos/{repo}/pulls/{pr}/comments/{int(draft['reply_to'])}/replies"
        elif draft.get("path") and draft.get("line"):
            # The user, 2026-11-30: a new inline review comment on one line of the PR diff.
            file_path, line = str(draft["path"]), int(draft["line"])
            if not re.fullmatch(r"[A-Za-z0-9_./@+-]{1,300}", file_path) or ".." in file_path or line < 1:
                return {"ok": False, "err": f"bad path or line: {file_path!r}:{line}", "steps": ["github refused"]}
            commit = str(draft.get("commit_id") or "")
            if not commit:
                head = subprocess.run(["gh", "pr", "view", str(pr), "-R", repo, "--json", "headRefOid", "-q", ".headRefOid"],
                                      capture_output=True, text=True, timeout=60)
                commit = head.stdout.strip()
            if not re.fullmatch(r"[0-9a-f]{40}", commit):
                return {"ok": False, "err": "could not find the PR head commit", "steps": ["github refused"]}
            side = "LEFT" if str(draft.get("side", "RIGHT")).upper() == "LEFT" else "RIGHT"
            path = f"repos/{repo}/pulls/{pr}/comments"
            extra = ["-f", f"commit_id={commit}", "-f", f"path={file_path}", "-F", f"line={line}", "-f", f"side={side}"]
        else:
            path = f"repos/{repo}/issues/{pr}/comments"
        try:
            run = subprocess.run(
                ["gh", "api", "-X", "POST", path, "-f", f"body={body}", *extra],
                capture_output=True, text=True, timeout=60,
            )
        except (OSError, subprocess.TimeoutExpired) as err:
            return {"ok": False, "err": f"gh failed to run: {err}", "steps": ["github send failed"]}
        if run.returncode != 0:
            return {"ok": False, "err": (run.stderr or run.stdout).strip()[:300], "steps": ["github send failed"]}
        try:
            posted = json.loads(run.stdout)
        except json.JSONDecodeError:
            posted = {}
        steps = ["github comment posted"]
        # The user, 2026-11-30: a reply in a review thread also resolves it, unless the draft says "resolve": false.
        if draft.get("reply_to") and draft.get("resolve", True):
            try:
                _, note = resolve_review_thread(repo, pr, int(draft["reply_to"]))
            except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError) as err:
                note = f"resolve failed: {err}"
            steps.append(note)
        return {
            "ok": True, "url": posted.get("html_url", ""), "result": run.stdout[:500],
            "args_matched": posted.get("body", body) == body, "steps": steps, "cost": 0,
        }

    raise ValueError(f"a '{kind}' draft has no send target")



def resolve_review_thread(repo: str, pr: int, comment_id: int) -> tuple[bool, str]:
    """Resolve the PR review thread that holds comment_id. Returns (resolved, note)."""
    owner, name = repo.split("/", 1)
    query = (
        "query($owner:String!,$name:String!,$pr:Int!,$after:String){repository(owner:$owner,name:$name){"
        "pullRequest(number:$pr){reviewThreads(first:100,after:$after){pageInfo{hasNextPage endCursor}"
        "nodes{id isResolved comments(first:100){nodes{databaseId}}}}}}}"
    )
    after = None
    for _ in range(20):
        args = ["gh", "api", "graphql", "-f", f"query={query}", "-F", f"owner={owner}", "-F", f"name={name}",
                "-F", f"pr={pr}"]
        if after:
            args += ["-F", f"after={after}"]
        run = subprocess.run(args, capture_output=True, text=True, timeout=60)
        if run.returncode != 0:
            return False, f"could not list review threads: {(run.stderr or run.stdout).strip()[:200]}"
        threads = json.loads(run.stdout)["data"]["repository"]["pullRequest"]["reviewThreads"]
        for t in threads["nodes"]:
            if any(c.get("databaseId") == comment_id for c in t["comments"]["nodes"]):
                if t["isResolved"]:
                    return True, "thread was already resolved"
                mutation = "mutation($id:ID!){resolveReviewThread(input:{threadId:$id}){thread{isResolved}}}"
                done = subprocess.run(["gh", "api", "graphql", "-f", f"query={mutation}", "-F", f"id={t['id']}"],
                                      capture_output=True, text=True, timeout=60)
                if done.returncode != 0:
                    return False, f"resolve failed: {(done.stderr or done.stdout).strip()[:200]}"
                return True, "thread resolved"
        if not threads["pageInfo"]["hasNextPage"]:
            break
        after = threads["pageInfo"]["endCursor"]
    return False, f"no review thread holds comment {comment_id}"


def _send_item(cid: str, i: int, expected_hash=None) -> dict:
    """Send item i of a multi-draft card. Call with _send_lock held."""
    key = str(i)
    with board_state() as st:
        e = entry(st, cid)
        card = load_card(cid)
        drafts = effective_drafts(card, e) or []
        if not 0 <= i < len(drafts):
            raise ValueError("no such draft on this card")
        d = drafts[i]
        if d["status"] in ("sent", "sending"):
            return {"ok": True, "url": d["url"], "skipped": True}
        check_draft_hash(d, expected_hash)
        e.setdefault("items", {})[key] = {"status": "sending"}
        add_log(e, f"send started (item {i + 1}, {d['kind']})")
    draft = {k: v for k, v in d.items() if k not in ("status", "url", "error", "edited", "label")}
    parent = draft.pop("thread_of", None)
    if parent is not None:
        # A thread reply to an earlier Slack draft on this card: take its ts from the sent link.
        p = drafts[parent] if isinstance(parent, int) and 0 <= parent < len(drafts) and parent != i else None
        m = re.search(r"/p(\d{10})(\d{6})", (p or {}).get("url", "")) if p and p.get("status") == "sent" else None
        if not m:
            with board_state() as st:
                e = entry(st, cid)
                e["items"][key] = {"status": "open"}
                add_log(e, f"item {i + 1} not sent: send item {(parent or 0) + 1} (the main post) first")
            return {"ok": False, "error": f"Send draft {(parent or 0) + 1} (the main post) first. This one replies in its thread."}
        draft["thread_ts"] = f"{m.group(1)}.{m.group(2)}"
    log(f"sending card {cid} item {i + 1} ({draft['kind']})")
    try:
        res = perform_send(draft)
    except Exception as err:  # keep the item retryable
        res = {"ok": False, "err": str(err), "steps": []}
    with board_state() as st:
        e = entry(st, cid)
        for step in res.get("steps", []):
            add_log(e, f"item {i + 1}: {step}")
        if not res["ok"]:
            e["items"][key] = {"status": "failed", "error": res["err"]}
            add_log(e, f"item {i + 1} send failed: {res['err']}")
            log(f"send failed for {cid} item {i + 1}: {res['err']}")
            return {"ok": False, "error": res["err"]}
        url = res.get("url", "")
        e["items"][key] = {"status": "sent", "url": url, "at": fl.now(), "args_matched": res["args_matched"]}
        add_log(e, f"item {i + 1} sent" + (f" {url}" if url else ""))
        log(f"sent card {cid} item {i + 1} {url} cost ${res.get('cost', 0):.4f}")
        total = len(card.get("drafts") or [])
        if all(e["items"].get(str(j), {}).get("status") == "sent" for j in range(total)):
            e["status"] = "sent"
            e["closed_at"] = fl.now()
            add_log(e, "all items sent")
        return {"ok": True, "url": url}


def do_send(cid: str, body: dict | None = None) -> dict:
    body = body or {}
    card = load_card(cid)
    if card is not None and card.get("drafts"):
        with _send_lock:
            with board_state() as st:
                status = entry(st, cid).get("status")
            if status not in (None, "open", "failed"):
                raise ValueError(f"card is {status}, not open")
            if card.get("invalid"):
                raise ValueError("card is not valid: " + "; ".join(card["invalid"]))
            if body.get("all"):
                expected = body.get("draft_sha256")
                if expected is not None:
                    current = effective_drafts(card, entry(fl.load_board_state(), cid)) or []
                    if not isinstance(expected, list) or len(expected) != len(current):
                        raise Refused(409, "draft_changed", "The drafts changed since you saw them. Nothing was sent.")
                    for d, h in zip(current, expected):
                        if d["status"] not in ("sent", "sending"):
                            check_draft_hash(d, h)
                results = []
                for i in range(len(card["drafts"])):
                    r = _send_item(cid, i, expected[i] if expected is not None else None)
                    results.append(r)
                    if not r["ok"]:
                        return {"ok": False, "error": f"item {i + 1}: {r['error']} (stopped, later items not sent)", "results": results}
                return {"ok": True, "results": results}
            if "index" not in body:
                raise ValueError("say which draft to send (index) or all")
            return _send_item(cid, int(body["index"]), body.get("draft_sha256"))
    with _send_lock:
        card = load_card(cid)
        if card is None:
            raise LookupError("no such card")
        with board_state() as st:
            e = entry(st, cid)
            if e.get("status") not in (None, "open", "failed"):
                raise ValueError(f"card is {e.get('status')}, not open")
            if card.get("invalid"):
                raise ValueError("card is not valid: " + "; ".join(card["invalid"]))
            draft = effective_draft(card, e)
            if not draft:
                raise ValueError("card has no draft")
            if draft["kind"] == "text":
                raise ValueError("a text draft has no send target")
            check_draft_hash(draft, body.get("draft_sha256"))
            e["status"] = "sending"
            add_log(e, f"send started ({draft['kind']})")
        log(f"sending card {cid} ({draft['kind']})")
        res = perform_send(draft)
        with board_state() as st:
            e = entry(st, cid)
            for step in res.get("steps", []):
                add_log(e, step)
            if not res["ok"]:
                e["status"] = "failed"
                add_log(e, f"send failed: {res['err']}")
                log(f"send failed for {cid}: {res['err']}")
                return {"ok": False, "error": res["err"]}
            url = res.get("url", "")
            e["status"] = "sent"
            e["closed_at"] = fl.now()
            e["sent"] = {"at": fl.now(), "url": url, "result": res["result"], "args_matched": res["args_matched"]}
            add_log(e, "sent" + (f" {url}" if url else "") + ("" if res["args_matched"] else " (WARNING: sent arguments differed from the draft)"))
            log(f"sent card {cid} {url} cost ${res.get('cost', 0):.4f}")
            return {"ok": True, "url": url, "args_matched": res["args_matched"]}


def notify_chief(cid: str, kind: str, title: str, detail: str, wake_now: bool) -> bool:
    """Record a board event for the chief. Wake it now, or let the watcher deliver it in its next batch."""
    added = fl.add_events(
        [{"source": "board", "kind": kind, "title": title, "key": f"board|{kind}|{cid}|{fl.now()}", "detail": detail}]
    )
    if not added or not wake_now:
        return False
    if fl.wake_chief(f"[board] the user acted on card {cid}. Run bin/events open and handle {added[0]['id']}."):
        fl.mark_delivered([added[0]["id"]])
        return True
    return False


_choosing: set[str] = set()
_choose_lock = threading.Lock()


def _choose_once(cid: str, body: dict) -> dict:
    """Run one choose per card: refuse a repeat while one runs or once the card is closed."""
    with _choose_lock:
        with board_state() as st:
            status = entry(st, cid).get("status", "open")
        if cid in _choosing:
            raise ValueError("this answer is already running. Wait for it to finish.")
        if status not in ("open", "failed"):
            raise ValueError(f"card is {status}, not open")
        _choosing.add(cid)
    try:
        return _do_action(cid, "choose", body)
    finally:
        with _choose_lock:
            _choosing.discard(cid)


def do_action(cid: str, action: str, body: dict) -> dict:
    if action == "choose":
        return _choose_once(cid, body)
    return _do_action(cid, action, body)


def _do_action(cid: str, action: str, body: dict) -> dict:
    card = load_card(cid)
    if card is None:
        raise LookupError("no such card")
    short = card.get("title", "")[:60]
    if action == "reply":
        text = str(body.get("text", "")).strip()
        saved = save_files(cid, body.get("files"))
        if saved:
            text = (text + "\n\n" if text else "") + "Attachments (open each with the Read tool):\n" + "\n".join(saved)
        if not text:
            raise ValueError("empty reply")
        if len(text) > MAX_REPLY:
            raise ValueError(f"reply is too long ({len(text)} characters, the limit is {MAX_REPLY})")
        one_line = " ".join(text.split())
        preview = one_line if len(one_line) <= 120 else one_line[:119] + "…"
        # The full message goes in the event detail, never cut. The title is only a preview.
        woke = notify_chief(
            cid, "reply", f"The user replied on card {cid} ({short}): {preview}",
            f"The user's full message (complete, not cut):\n{text}\n\nUpdate out/cards/{cid}.json if needed. "
            "If this is a correction, follow the Corrections section.", True,
        )
        with board_state() as st:
            add_log(entry(st, cid), f"User: {one_line}")
        return {"ok": True, "delivered": woke}

    if action == "choose":
        choice = str(body.get("choice", ""))
        if choice not in (card.get("choices") or []):
            raise ValueError("not one of this card's answers")
        task_note = ""
        task = str(card.get("task") or "")
        verb = TASK_ACTIONS.get(choice)
        if verb and re.fullmatch(r"tk_[0-9a-f]+", task):
            cmd = [str(ROOT / "bin" / "tasks"), verb, task]
            if verb == "cancel":
                cmd.append("The user cancelled it on the board")
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=600, cwd=str(ROOT))
            if r.returncode != 0:
                raise ValueError(f"bin/tasks {verb} {task} failed: {(r.stderr or r.stdout).strip()[:400]}")
            task_note = f" The board ran bin/tasks {verb} {task}: {(r.stdout or '').strip()[:300]}"
        if choice == PATCH_CHOICE:
            task_note = run_patch(card)
        if choice == PUSH_ONTO_CHOICE:
            onto = card.get("onto") or {}
            if not re.fullmatch(r"tk_[0-9a-f]+", task) or not onto.get("branch") or not onto.get("lease"):
                raise ValueError("this card needs task and onto.branch and onto.lease")
            cmd = [str(ROOT / "bin" / "tasks"), "push-onto", task, str(onto["branch"]), str(onto["lease"]), str(onto.get("pr", ""))]
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=600, cwd=str(ROOT))
            if r.returncode != 0:
                raise ValueError(f"bin/tasks push-onto {task} failed: {(r.stderr or r.stdout).strip()[:400]}")
            task_note = f" The board ran bin/tasks push-onto {task}: {(r.stdout or '').strip()[:300]}"
        with board_state() as st:
            e = entry(st, cid)
            if e.get("status", "open") not in ("open", "failed"):
                raise ValueError(f"card is {e.get('status')}, not open")
            e["status"] = "done"
            e["choice"] = choice
            e["closed_at"] = fl.now()
            e.pop("snooze_until", None)
            add_log(e, f"The user chose: {choice}")
        woke = notify_chief(
            cid, "choice", f"The user chose \"{choice}\" on card {cid} ({short})",
            f"Act on this answer now. The card is closed on the board. If the answer needs more work from the user, write a new card.{task_note}", True,
        )
        return {"ok": True, "delivered": woke}

    notice = None
    with board_state() as st:
        e = entry(st, cid)
        if action == "save" and card.get("drafts") and "index" in body:
            i = int(body["index"])
            if not 0 <= i < len(card["drafts"]):
                raise ValueError("no such draft on this card")
            if e.get("items", {}).get(str(i), {}).get("status") == "sent":
                raise ValueError("that draft was already sent")
            text = str(body.get("body", ""))
            if not text.strip():
                raise ValueError("empty draft")
            item = {"body": text}
            if card["drafts"][i].get("kind") == "email_new":
                for k in ("to", "cc", "bcc"):
                    if k in body:
                        v = body[k]
                        item[k] = [a.strip() for a in v.split(",") if a.strip()] if isinstance(v, str) else list(v or [])
                if "subject" in body:
                    item["subject"] = str(body["subject"])
                if "to" in item and not item["to"]:
                    raise ValueError("an email needs at least one To address")
            e.setdefault("item_edits", {})[str(i)] = item
            e.setdefault("item_edits_base", {})[str(i)] = draft_fingerprint(card["drafts"][i])
            add_log(e, f"item {i + 1} edited")
        elif action == "save":
            allowed = {"body", "subject", "to", "cc", "bcc"}
            edits = {k: v for k, v in body.items() if k in allowed}
            for k in ("to", "cc", "bcc"):
                if k in edits and isinstance(edits[k], str):
                    edits[k] = [a.strip() for a in edits[k].split(",") if a.strip()]
            # Edits of an older version of the draft are dropped, not mixed into the new one.
            kept = e.get("edits", {}) if edits_hold(e.get("edits_base"), card.get("draft")) else {}
            e["edits"] = {**kept, **edits}
            e["edits_base"] = draft_fingerprint(card.get("draft"))
            add_log(e, "draft edited")
        elif action in ("done", "dismiss"):
            e["status"] = "done" if action == "done" else "dismissed"
            e["closed_at"] = fl.now()
            e.pop("snooze_until", None)
            add_log(e, action)
            notice = (action, short)
        elif action == "reopen":
            e["status"] = "open"
            e.pop("snooze_until", None)
            e.pop("closed_at", None)
            add_log(e, "reopened")
        elif action == "snooze":
            until = str(body.get("until", ""))
            try:
                dt = datetime.fromisoformat(until.replace("Z", "+00:00"))
            except ValueError:
                raise ValueError("bad snooze time")
            if dt.tzinfo is None:
                dt = dt.astimezone()
            e["status"] = "open"
            e["snooze_until"] = dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            add_log(e, f"snoozed until {e['snooze_until']}")
        else:
            raise ValueError("unknown action")
    if notice:
        verb = "marked done (handled it)" if notice[0] == "done" else "dismissed (not worth doing)"
        notify_chief(
            cid, notice[0], f"The user {verb} card {cid} ({notice[1]})",
            "No action needed on the card. Note what the user dismisses: if the same kind of card keeps getting dismissed, propose a rule.", False,
        )
    return {"ok": True}


# ---------- signed approvals ----------


def approval_settings() -> tuple:
    """(mode, pinned key). An unknown mode counts as enforce, so a typo never turns checks off."""
    cfg = fl.load_config()
    mode = cfg.get("board_approval_mode", "verify")
    return ("verify" if mode == "verify" else "enforce"), str(cfg.get("board_approval_key") or "")


def needs_approval(action: str, body: dict) -> bool:
    return action == "send" or (action == "choose" and body.get("choice") in SIGNED_CHOICES)


_nonces: dict = {}
_nonce_lock = threading.Lock()


def fresh_nonce(nonce: str, stamp: int) -> bool:
    """Record a nonce. False when it was used before. Old ones are dropped once their time is refused anyway."""
    now = time.time()
    with _nonce_lock:
        for n, t in list(_nonces.items()):
            if now - t > APPROVAL_MAX_AGE:
                del _nonces[n]
        if nonce in _nonces:
            return False
        _nonces[nonce] = stamp
        return True


def verify_signature(key_b64: str, message: bytes, sig_b64: str) -> bool:
    """ECDSA P-256 with SHA-256, checked by the openssl that ships with macOS. Key and signature go in through pipes."""
    try:
        der = base64.b64decode(key_b64, validate=True)
        sig = base64.b64decode(sig_b64, validate=True)
    except ValueError:
        return False
    b64 = base64.b64encode(der).decode()
    pem = ("-----BEGIN PUBLIC KEY-----\n" + "\n".join(b64[i:i + 64] for i in range(0, len(b64), 64)) + "\n-----END PUBLIC KEY-----\n").encode()
    fds = []
    try:
        for data in (pem, sig):
            r, w = os.pipe()
            os.write(w, data)
            os.close(w)
            fds.append(r)
        res = subprocess.run(
            [OPENSSL, "dgst", "-sha256", "-verify", f"/dev/fd/{fds[0]}", "-signature", f"/dev/fd/{fds[1]}"],
            input=message, capture_output=True, pass_fds=fds, timeout=10,
        )
        return res.returncode == 0 and res.stdout.strip() == b"Verified OK"
    except (OSError, subprocess.SubprocessError) as err:
        log(f"approval: openssl failed: {err}")
        return False
    finally:
        for fd in fds:
            os.close(fd)


def check_approval(headers, method: str, path: str, raw: bytes) -> None:
    """Raise Refused unless this loopback request is signed well, or unsigned in verify mode."""
    mode, key = approval_settings()
    sig, stamp, nonce = (headers.get(h, "") for h in ("X-Board-Signature", "X-Board-Timestamp", "X-Board-Nonce"))
    if not (sig or stamp or nonce):
        if mode == "enforce":
            raise Refused(403, "unsigned", "This needs Touch ID from the Mac app. Nothing was sent.")
        log(f"approval: unsigned {path} allowed in verify mode")
        return
    if not key:
        raise Refused(403, "no_key", "No app key is pinned on the server (board_approval_key). Nothing was sent.")
    try:
        t = int(stamp)
    except ValueError:
        t = 0
    if abs(time.time() - t) > APPROVAL_MAX_AGE:
        raise Refused(403, "stale", "The approval is more than 60 seconds old. Nothing was sent. Try again.")
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", nonce):
        raise Refused(403, "signature", "The signature was refused (bad nonce). Nothing was sent.")
    message = "\n".join([APPROVAL_VERSION, method, path, str(t), nonce, hashlib.sha256(raw).hexdigest()]).encode()
    if not verify_signature(key, message, sig):
        raise Refused(403, "signature", "The signature was refused. Nothing was sent.")
    if not fresh_nonce(nonce, t):
        raise Refused(403, "replay", "This approval was already used. Nothing was sent.")
    log(f"approval: signed {path} verified")


def write_token_file() -> None:
    """The per-start token, for the Mac app. Only the user's account can read it."""
    fl.STATE.mkdir(parents=True, exist_ok=True)
    tmp = TOKEN_FILE.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(TOKEN)
    os.chmod(tmp, 0o600)
    tmp.replace(TOKEN_FILE)


def own_address(ip: str, bind_ip: str) -> bool:
    """True when ip belongs to this Mac: loopback, the bind address, or any address it can bind."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if addr.is_loopback or addr.is_unspecified or ip == bind_ip:
        return True
    with socket.socket(socket.AF_INET6 if addr.version == 6 else socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.bind((ip, 0))
            return True
        except OSError:
            return False


# ---------- HTTP ----------


class Handler(BaseHTTPRequestHandler):
    server_version = "FleetBoard"

    def log_message(self, fmt, *args):  # keep the log quiet
        pass

    def _host_ok(self) -> bool:  # tailscale-listen patch
        if getattr(self.server, "remote_only", None) is not None:
            if self.client_address[0] not in self.server.remote_only:
                return False
        return self.headers.get("Host", "") in ALLOWED_HOSTS

    def _json(self, code: int, obj) -> None:
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self._host_ok():
            return self._json(403, {"error": "bad host"})
        if self.path in ("/", "/index.html"):
            html = INDEX.read_text().replace("__BOARD_TOKEN__", TOKEN).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
            return
        if self.path == "/chloe.png":
            img = ROOT / "out" / "chloe" / "chloe-512.png"
            if img.exists():
                data = img.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
        if self.path == "/api/cards":
            try:
                last_run = json.loads((fl.STATE / "watcher.json").read_text()).get("last_run")
            except (OSError, ValueError):
                last_run = None
            try:
                attack = json.loads((ROOT / "out" / "board" / "attack.json").read_text())
            except (OSError, ValueError):
                attack = None
            try:
                claude_usage = json.loads((ROOT / "out" / "board" / "claude-usage.json").read_text())
            except (OSError, ValueError):
                claude_usage = None
            mode, _ = approval_settings()
            linear = fl.load_config().get("linear", {})
            return self._json(200, {"cards": all_cards(), "now": fl.now(), "watcher_last_run": last_run, "attack": attack, "replying": open_replies(), "claude_usage": claude_usage,
                                    "api_version": API_VERSION, "approval": {"mode": mode, "signed_choices": SIGNED_CHOICES},
                                    "linear": {"workspace": linear.get("workspace", ""), "team_keys": linear.get("team_keys", [])}})
        if self.path == "/api/projects":  # projects patch: reads files only, never Linear
            return self._json(200, projects_summary())
        if self.path == "/api/chat":
            return self._json(200, {"messages": chat_read()})
        if self.path.startswith("/api/upload?"):
            p = Path((parse_qs(urlparse(self.path).query).get("p") or [""])[0]).resolve()
            base = UPLOADS.resolve()
            if base not in p.parents or not p.is_file():
                return self._json(404, {"error": "not found"})
            data = p.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", mimetypes.guess_type(p.name)[0] or "application/octet-stream")
            self.send_header("Cache-Control", "private, max-age=3600")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self._json(404, {"error": "not found"})

    def do_POST(self):
        if not self._host_ok() or self.headers.get("X-Board-Token") != TOKEN:
            return self._json(403, {"error": "forbidden"})
        if self.path == "/api/chat":
            try:
                length = min(int(self.headers.get("Content-Length", "0")), MAX_BODY)
                return self._json(200, do_chat(json.loads(self.rfile.read(length) or b"{}")))
            except ValueError as err:
                return self._json(400, {"error": str(err)})
            except Exception as err:  # never take the server down
                log(f"error on {self.path}: {err}")
                return self._json(500, {"error": str(err)})
        stop = re.fullmatch(r"/api/chat/stop|/api/cards/([A-Za-z0-9_.-]+)/reply/cancel", self.path)
        if stop:
            # Neither one sends anything outward, so neither needs Touch ID.
            try:
                return self._json(200, do_chat_stop() if stop.group(1) is None else cancel_reply(stop.group(1)))
            except LookupError as err:
                return self._json(404, {"error": str(err)})
            except AlreadyDelivered as err:
                return self._json(409, {"error": str(err), "delivered": True})
            except Exception as err:  # never take the server down
                log(f"error on {self.path}: {err}")
                return self._json(500, {"error": str(err)})
        m = re.fullmatch(r"/api/cards/([A-Za-z0-9_.-]+)/(send|save|done|dismiss|reopen|snooze|reply|choose)", self.path)
        if not m:
            return self._json(404, {"error": "not found"})
        try:
            length = min(int(self.headers.get("Content-Length", "0")), MAX_BODY)
            raw = self.rfile.read(length)
            body = json.loads(raw or b"{}")
            cid, action = m.groups()
            # The loopback listener serves this Mac. The remote listener (the phone) has no Touch ID.
            if getattr(self.server, "remote_only", None) is None and needs_approval(action, body):
                check_approval(self.headers, "POST", self.path, raw)
            result = do_send(cid, body) if action == "send" else do_action(cid, action, body)
            self._json(200, result)
        except Refused as err:
            log(f"approval refused on {self.path}: {err.reason}")
            self._json(err.status, {"error": str(err), "refused": err.reason})
        except LookupError as err:
            self._json(404, {"error": str(err)})
        except ValueError as err:
            self._json(400, {"error": str(err)})
        except Exception as err:  # never take the server down
            log(f"error on {self.path}: {err}")
            self._json(500, {"error": str(err)})


# projects patch: one summary per project for GET /api/projects, from a Linear cache the
# board refreshes on a timer (board_projects_refresh_s, default 900, 0 turns it off).
PROJECTS_REGISTRY = ROOT / "out" / "projects" / "registry.json"
PROJECTS_CACHE = fl.STATE / "linear-projects.json"


def projects_summary() -> dict:
    try:
        import tasks as task_log
        task_list = list(task_log.task_state().values())
    except Exception as err:
        log(f"projects: task log unreadable: {err}")
        task_list = []
    attack = project_summary.read_json(ROOT / "out" / "board" / "attack.json", {}) or {}
    return project_summary.summarize(
        registry=project_summary.read_json(PROJECTS_REGISTRY, {}),
        cards=all_cards(),
        tasks=task_list,
        waiting=attack.get("waiting") or [],
        cache=project_summary.read_json(PROJECTS_CACHE, {}),
        now=datetime.now(timezone.utc),
    )


def _start_projects_cache():
    every = int(fl.load_config().get("board_projects_refresh_s", 900))
    if every <= 0:
        return

    def run():
        while True:
            cache = project_summary.refresh_cache(project_summary.read_json(PROJECTS_REGISTRY, {}), PROJECTS_CACHE,
                                                  fl.linear_graphql, datetime.now(timezone.utc))
            if cache.get("error"):
                log(f"projects: Linear read failed, kept the last good copy: {cache['error']}")
            time.sleep(every)

    threading.Thread(target=run, daemon=True).start()


def main():
    fl.CARDS.mkdir(parents=True, exist_ok=True)
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    write_token_file()
    log(f"listening on http://127.0.0.1:{PORT}")
    _start_remote_listener()
    _start_projects_cache()
    srv.serve_forever()


def _start_remote_listener():  # tailscale-listen patch
    import threading, time
    cfg = fl.load_config()
    bind_ip = cfg.get("board_remote_bind")
    clients = set(cfg.get("board_remote_clients", []))
    if not bind_ip or not clients:
        return
    own = sorted(c for c in clients if own_address(c, bind_ip))
    if own:  # touchid patch: this Mac would skip its own signature checks through the phone listener
        log(f"remote listener not started: board_remote_clients holds this Mac's own address {own}")
        return

    def run():
        while True:
            try:
                rs = ThreadingHTTPServer((bind_ip, PORT), Handler)
                rs.remote_only = clients
                log(f"remote listener on http://{bind_ip}:{PORT} for {sorted(clients)}")
                rs.serve_forever()
            except OSError as err:
                log(f"remote listener not up ({err}), retry in 30s")
                time.sleep(30)

    threading.Thread(target=run, daemon=True).start()


if __name__ == "__main__":
    main()
