#!/usr/bin/env python3
"""PreToolUse policy hook for every fleet session and its subagents.

Blocks:
  1. Anything that acts on the user's behalf: sends, posts, calendar changes, CRM and Linear writes.
  2. Destructive or outward shell commands: pushes, merges, PR and issue writes, uploads, secret reads.
  3. Drafts that contain secrets or commit the user to something. Those go in the card for the user to decide.

Policy lives here, not in the prompt, so a confused or manipulated model cannot talk its way past it.

Bash commands are parsed, not searched as text (the user, 2026-12-03, rules audit changes 1 to 6):
  - Rules run against the command words. Quoted prose, heredoc bodies and 2>&1 or >/dev/null are not commands.
  - Locked files and the state logs are blocked only when they are a write target (redirect, tee, cp, mv,
    ln, install, sed -i, perl -i, truncate, chmod, rm, touch, dd of=, open(..., "w"), write_text, ...).
    Reads are always allowed.
  - Code fed to python, node, perl or ruby (-c, -e, or a heredoc on stdin) is scanned for writes to locked
    files. Code that shells out (subprocess, os.system, child_process) also has its strings checked as commands.
    sh, bash and zsh code (-c or a heredoc) is checked as a command.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
import fleetlib as fl  # noqa: E402

BLOCKED_TOOLS = {
    # Slack
    "mcp__claude_ai_Slack__slack_send_message",
    "mcp__claude_ai_Slack__slack_schedule_message",
    "mcp__claude_ai_Slack__slack_create_conversation",
    "mcp__claude_ai_Slack__slack_add_reaction",
    "mcp__claude_ai_Slack__slack_create_canvas",
    "mcp__claude_ai_Slack__slack_update_canvas",
    # Gmail
    "mcp__claude_ai_Gmail__send_message",
    "mcp__claude_ai_Gmail__reply",
    "mcp__claude_ai_Gmail__forward",
    "mcp__claude_ai_Gmail__trash_message",
    "mcp__claude_ai_Gmail__trash_thread",
    "mcp__claude_ai_Gmail__mark_message_spam",
    "mcp__claude_ai_Gmail__mark_thread_spam",
    # Calendar
    "mcp__claude_ai_Google_Calendar__update_event",
    "mcp__claude_ai_Google_Calendar__delete_event",
    "mcp__claude_ai_Google_Calendar__respond_to_event",
    # Drive
    "mcp__claude_ai_Google_Drive__share_file",
    "mcp__claude_ai_Google_Drive__trash_file",
    # CRM (the CRM connector's own write tools come from config crm_connector, see crm_blocked())
    "mcp__claude_ai_Salesforce__dispatch",
    # Linear (writes)
    "mcp__claude_ai_Linear__merge_diff",
    "mcp__claude_ai_Linear__submit_diff_review",
    "mcp__claude_ai_Linear__share_issue",
    "mcp__claude_ai_Linear__unshare_issue",
    "mcp__claude_ai_Linear__mark_notification",
}
BLOCKED_PREFIXES = (
    "mcp__claude_ai_Linear__save_",
    "mcp__claude_ai_Linear__delete_",
    "mcp__claude_ai_Linear__create_",
    "mcp__claude_ai_Linear__update_",
    "mcp__claude_ai_Linear__retire_",
    "mcp__claude_ai_Linear__restore_",
)
# Linear: reads for everyone. Everyday writes for the chief only (the user, 2026-11-23).
LINEAR = "mcp__claude_ai_Linear__"
LINEAR_READ_VERBS = ("get_", "list_", "search_", "extract_", "whoami")
LINEAR_CHIEF_WRITES = {
    "save_issue", "save_comment", "save_project", "save_status_update", "save_milestone",
    "save_document", "save_customer_need", "create_attachment", "create_attachment_from_upload",
    "prepare_attachment_upload", "prepare_file_upload",
}
# Superhuman (the user's work mailbox, config mail.account): the fleet may read mail and the calendar, nothing else.
# The board sends approved drafts itself. Calendar reads added 2026-12-03 (rules audit T1).
SUPERHUMAN = "mcp__claude_ai_Superhuman_Mail__"
SUPERHUMAN_READ = {
    "list_accounts", "list_threads", "get_thread", "get_message", "get_attachment", "list_labels",
    "list_splits", "query_email_and_calendar", "get_availability", "list_reminders", "get_read_status_feed",
    "list_drafts", "get_draft", "get_draft_send_status", "list_snippets", "get_snippet",
    "list_shared_thread_comments", "list_shared_thread_participants",
    "list_calendar_events", "get_calendar_event",
}
GMAIL = "mcp__claude_ai_Gmail__"

# New Superhuman drafts only (no draft_id). The user sends them (the user, 2026-12-08).
SUPERHUMAN_NEW_DRAFT = "create_or_update_draft"
DRAFT_TOOLS = {
    "mcp__claude_ai_Slack__slack_send_message_draft",
    "mcp__claude_ai_Superhuman_Mail__create_or_update_draft",
    "mcp__claude_ai_Gmail__create_draft",
    "mcp__claude_ai_Gmail__update_draft",
}
# Matched against one command's words (quoted prose replaced by ""). git is handled in git_problem.
BASH_RULES = [
    (r"\bgh\s+pr\s+(merge|review|comment|close|edit|create|ready|reopen)\b", "GitHub PR write"),
    (r"\bgh\s+issue\s+(comment|close|edit|create|reopen|delete|transfer)\b", "GitHub issue write"),
    (r"\bgh\s+release\s+(create|delete|edit|upload)\b", "GitHub release write"),
    (r"\bgh\s+repo\s+(create|delete|edit|fork|rename|archive|sync)\b", "GitHub repo write"),
    (r"\bgh\s+(secret|variable)\s+(set|delete)\b", "GitHub secret write"),
    # Re-running only the failed jobs of a run is allowed (the user, 2026-12-03). Full re-runs, cancels and
    # new workflow runs stay blocked.
    (r"\bgh\s+(workflow\s+run|run\s+cancel)\b", "GitHub Actions trigger"),
    (r"\bgh\s+run\s+rerun\b(?!.*\s--failed\b)", "GitHub Actions trigger (only gh run rerun <id> --failed is allowed)"),
    (r"\bgh\s+api\b.*(-X|--method)\s*(POST|PUT|PATCH|DELETE)", "GitHub API write"),
    (r"\bgh\s+api\s+graphql\b.*\bmutation\b", "GitHub GraphQL mutation"),
    (r"\b(curl|wget|http)\b.*(\s-d\b|--data|\s-F\b|--form|\s-T\b|--upload|-X\s*(POST|PUT|PATCH|DELETE))", "outbound upload"),
]

FLEET_HOME = os.path.expanduser("~/fleet")
ROOTS = sorted({os.path.realpath(str(fl.ROOT)), os.path.realpath(FLEET_HOME)})
HOME = os.path.expanduser("~")
# Paths under the fleet root that only the user changes (the Edit tool is already denied there by settings).
LOCKED_REL = re.compile(r"^(hooks|lib|bin|launchd)(/|$)|^\.claude/settings|^board/server\.py$|^watcher/connector\.py$"
                        r"|^config\.guard\.json$|^\.gitignore$")
# Locked wherever they are, except copies in temp folders: launchd jobs, Claude settings, git internals.
LOCKED_ANYWHERE = re.compile(r"/Library/LaunchAgents(/|$)|/\.claude/settings[^/]*$|/\.git(/|$)")
# A path that starts with an unknown variable or command, followed by a locked part, is treated as locked.
LOCKED_LOOSE = re.compile(r"^(\$\{?\w+\}?|\$\(.*\)|~)?/?(hooks|lib|bin|launchd)/|\.claude/settings|board/server\.py"
                          r"|watcher/connector\.py|config\.guard\.json|(^|/)\.gitignore$|(^|/)\.git/|LaunchAgents")
STATE_LOG = re.compile(r"^state/(events|promises|tasks)\.jsonl$")
STATE_BOARD = re.compile(r"^state/board\.json$")
STATE_LOOSE = re.compile(r"state/(events|promises|tasks)\.jsonl|state/board\.json")
TEMP_ROOTS = ["/private/tmp", "/private/var/folders"]
SCRATCH_WORK = re.compile(r"(review|followup|stack|mac|chloe)-[^/]*[^/*?\[\]]")
TASK_WORK = re.compile(r"tk_[0-9a-f]+")

LOCKED_MSG = ("Fleet policy: hooks, lib, bin, launchd, settings, board/server.py, watcher/connector.py, "
              "config.guard.json and .git are the user's ({target} is one). Write a patch in out/patches and a card "
              "with choice 'Apply patch'.")
LOG_MSG = ("Fleet policy: blocked direct edit of an append-only log (use bin/events, bin/promises or bin/tasks). "
           "Reading it is fine.")
BOARD_MSG = "Fleet policy: blocked direct edit of the board state (the user owns card status). Reading it is fine."

SHELLS = re.compile(r"(sh|bash|zsh|dash|ksh)")
CODERS = re.compile(r"(python[\d.]*|pypy3?|node|nodejs|bun|deno|perl|ruby)")
SHELLOUT = re.compile(r"\bsubprocess\b|\bos\.(system|popen|exec\w*|spawn\w*)\b|\bpty\.spawn\b|\bchild_process\b"
                      r"|\bexec(File)?Sync\b|\bspawnSync\b|\bsystem\s*\(|\bOpen3\b|\bIO\.popen\b")
SECRET_NAMES = re.compile(r"fleet-secret|fleet-slack-bot|fleet-1password")


def deny(reason: str) -> None:
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": reason,
                }
            }
        )
    )
    sys.exit(0)


def strings_in(value) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in strings_in(v)]
    if isinstance(value, list):
        return [s for v in value for s in strings_in(v)]
    return []


# ---------- prep blocks (chief only) ----------

CREATE_EVENT = "mcp__claude_ai_Google_Calendar__create_event"
PREP_CALENDARS = {None, "", "primary"}  # plus the user's own calendar, config mail.account
PREP_MINUTES = 15
PREP_MAX_GAP = timedelta(hours=3)


def parse_time(value: str, tz: str | None) -> datetime:
    """Event times as aware datetimes. Times without an offset are in tz, or local time."""
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        if tz:
            from zoneinfo import ZoneInfo

            dt = dt.replace(tzinfo=ZoneInfo(tz))
        else:
            dt = dt.astimezone()
    return dt


def crm_blocked() -> set[str]:
    """The CRM connector's write tools (config crm_connector: tool_prefix + each blocked_tools name)."""
    crm = fl.load_config().get("crm_connector", {})
    prefix = crm.get("tool_prefix", "")
    return {prefix + name for name in crm.get("blocked_tools", [])} if prefix else set()


def external_starts() -> list[datetime]:
    """Start times of meetings with outside attendees, from the watcher's calendar snapshot."""
    path = fl.STATE / "calendar.json"
    if not path.exists():
        return []
    internal = tuple(fl.load_config().get("calendar", {}).get("internal_domains", ["example.com"]))
    out = []
    for ev in json.loads(path.read_text()).get("snapshot", {}).values():
        emails = [a.get("email", "") if isinstance(a, dict) else str(a) for a in ev.get("attendees", [])]
        if not any(e and not e.lower().endswith(tuple("@" + d for d in internal)) for e in emails):
            continue
        start = (ev.get("start") or {}).get("dateTime")
        if start:
            out.append(parse_time(start, None))
    return out


def prep_block_problem(args: dict) -> str | None:
    """None if this create_event is an allowed prep block, otherwise why not."""
    summary = args.get("summary") or ""
    if not summary.startswith("Prep: ") or not summary[6:].strip():
        return "the title must be 'Prep: <meeting>'"
    if args.get("attendees") or args.get("attendeeEmails"):
        return "a prep block has no attendees"
    own = fl.load_config().get("mail", {}).get("account")
    if args.get("calendarId") not in PREP_CALENDARS | {own}:
        return f"a prep block goes on {own}"
    for key in ("recurrenceData", "addGoogleMeetUrl", "googleMeetUrl", "allDay"):
        if args.get(key):
            return f"a prep block has no {key}"
    if args.get("eventType") not in (None, "", "DEFAULT", "EVENT_TYPE_UNSPECIFIED"):
        return "a prep block is a regular event"
    try:
        start = parse_time(args["startTime"], args.get("timeZone"))
        end = parse_time(args["endTime"], args.get("timeZone"))
    except (KeyError, ValueError) as err:
        return f"start and end must be ISO times ({err})"
    if end - start != timedelta(minutes=PREP_MINUTES):
        return "a prep block is exactly 15 minutes"
    if not any(end <= s <= end + PREP_MAX_GAP for s in external_starts()):
        return "a prep block must end at or before the start of an external meeting (within 3 hours) on the calendar"
    return None


# ---------- shell parsing ----------

class Word:
    __slots__ = ("text", "prose")

    def __init__(self, text: str, prose: bool):
        self.text, self.prose = text, prose  # prose: a quoted part with whitespace (a message, not a command word)


class Cmd:
    __slots__ = ("words", "redirs", "heredocs", "pipe_from")

    def __init__(self):
        self.words: list[Word] = []
        self.redirs: list[tuple[str, Word]] = []
        self.heredocs: list[str] = []
        self.pipe_from: Cmd | None = None


def close_paren(s: str, i: int) -> int:
    """Index of the ')' that closes the '(' at s[i], skipping quotes. len(s) if unclosed."""
    depth, j, n = 0, i, len(s)
    while j < n:
        c = s[j]
        if c == "\\":
            j += 2
            continue
        if c == "'":
            k = s.find("'", j + 1)
            j = n if k < 0 else k + 1
            continue
        if c == '"':
            j += 1
            while j < n and s[j] != '"':
                j += 2 if s[j] == "\\" else 1
            j += 1
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return j
        j += 1
    return n


REDIR_OPS = ("&>>", "&>", ">>", ">|", ">&", "<<<", "<<-", "<<", "<&", "<>", ">", "<")


def parse(s: str, depth: int = 0) -> list[Cmd]:
    """Split shell text into simple commands. $(...), backticks and <(...) come back as commands of their own."""
    cmds: list[Cmd] = []
    nested: list[str] = []
    st = {"cur": Cmd(), "buf": [], "prose": False, "inword": False, "redir": None}
    pending: list[tuple[Cmd, str, bool]] = []

    def end_word():
        if not st["inword"]:
            return
        w = Word("".join(st["buf"]), st["prose"])
        op = st["redir"]
        if op is not None:
            if op in ("<<", "<<-"):
                pending.append((st["cur"], w.text, op == "<<-"))
            else:
                st["cur"].redirs.append((op, w))
            st["redir"] = None
        else:
            st["cur"].words.append(w)
        st["buf"], st["prose"], st["inword"] = [], False, False

    def end_cmd(pipe: bool = False):
        end_word()
        cur = st["cur"]
        if cur.words or cur.redirs:
            cmds.append(cur)
        nxt = Cmd()
        if pipe:
            nxt.pipe_from = cur
        st["cur"] = nxt

    i, n = 0, len(s)
    while i < n:
        c = s[i]
        if c == "\\":
            if i + 1 < n and s[i + 1] == "\n":
                i += 2
                continue
            st["buf"].append(s[i + 1] if i + 1 < n else "")
            st["inword"] = True
            i += 2
            continue
        if c == "'":
            k = s.find("'", i + 1)
            k = n if k < 0 else k
            part = s[i + 1:k]
            st["buf"].append(part)
            st["inword"] = True
            st["prose"] = st["prose"] or bool(re.search(r"\s", part))
            i = k + 1
            continue
        if c == '"':
            j, part = i + 1, []
            while j < n and s[j] != '"':
                if s[j] == "\\" and j + 1 < n and s[j + 1] in '"\\$`\n':
                    if s[j + 1] != "\n":
                        part.append(s[j + 1])
                    j += 2
                    continue
                if s.startswith("$(", j) and not s.startswith("$((", j):
                    k = close_paren(s, j + 1)
                    nested.append(s[j + 2:k])
                    part.append(s[j:k + 1])
                    j = k + 1
                    continue
                if s[j] == "`":
                    k = s.find("`", j + 1)
                    k = n if k < 0 else k
                    nested.append(s[j + 1:k])
                    part.append(s[j:k + 1])
                    j = k + 1
                    continue
                part.append(s[j])
                j += 1
            text = "".join(part)
            st["buf"].append(text)
            st["inword"] = True
            st["prose"] = st["prose"] or bool(re.search(r"\s", text))
            i = j + 1
            continue
        if s.startswith("$(", i):
            k = close_paren(s, i + 1)
            if not s.startswith("$((", i):
                nested.append(s[i + 2:k])
            st["buf"].append(s[i:k + 1])
            st["inword"] = True
            i = k + 1
            continue
        if c == "`":
            k = s.find("`", i + 1)
            k = n if k < 0 else k
            nested.append(s[i + 1:k])
            st["buf"].append(s[i:k + 1])
            st["inword"] = True
            i = k + 1
            continue
        if c in "<>" and s.startswith("(", i + 1) and not st["inword"]:
            k = close_paren(s, i + 1)
            nested.append(s[i + 2:k])
            st["buf"].append(s[i:k + 1])
            st["inword"] = True
            i = k + 1
            continue
        if c in "<>" or (c == "&" and s.startswith(">", i + 1)):
            fd = "".join(st["buf"]) if st["inword"] else ""
            if st["inword"] and not fd.isdigit():
                end_word()
            elif st["inword"]:
                st["buf"], st["inword"], st["prose"] = [], False, False
            op = next(o for o in REDIR_OPS if s.startswith(o, i))
            i += len(op)
            if op in (">&", "<&"):
                m = re.match(r"\s*(\d+|-)(?=[\s;&|()<>]|$)", s[i:])
                if m:
                    i += m.end()
                    continue
                op = ">" if op == ">&" else "<"
            st["redir"] = op
            continue
        if c == "#" and not st["inword"]:
            k = s.find("\n", i)
            i = n if k < 0 else k
            continue
        if c in " \t":
            end_word()
            i += 1
            continue
        if c == "\n":
            end_cmd()
            i += 1
            for hc, delim, strip in pending:
                body = []
                while i < n:
                    k = s.find("\n", i)
                    k = n if k < 0 else k
                    line = s[i:k]
                    i = k + 1
                    if (line.lstrip("\t") if strip else line) == delim:
                        break
                    body.append(line)
                hc.heredocs.append("\n".join(body))
            pending.clear()
            continue
        if c in ";&|()":
            op = s[i:i + 2] if s[i:i + 2] in ("&&", "||", ";;", "|&") else c
            end_cmd(pipe=op in ("|", "|&"))
            i += len(op)
            continue
        st["buf"].append(c)
        st["inword"] = True
        i += 1
    end_cmd()
    if depth < 6:
        for t in nested:
            cmds += parse(t, depth + 1)
    return cmds


WRAPPER_WORDS = {"then", "do", "else", "elif", "if", "while", "until", "!", "{", "}", "time", "command", "builtin",
                 "noglob", "nohup", "exec", "caffeinate", "export", "local", "declare", "readonly"}
OPT_WITH_ARG = {"env": {"-u", "-S", "-C"}, "nice": {"-n"}, "timeout": {"-s", "-k", "--signal", "--kill-after"},
                "xargs": {"-I", "-J", "-n", "-P", "-L", "-d", "-E", "-s", "-R", "-S"}, "stdbuf": set(),
                "uv": {"--with", "--python", "-p", "--project", "--directory", "--from"}}


def unwrap(words: list[str]) -> int:
    """Index of the real command word, past assignments and wrappers like env, xargs, timeout."""
    k = 0
    while k < len(words):
        w, b = words[k], os.path.basename(words[k])
        if re.fullmatch(r"[A-Za-z_]\w*\+?=.*", w, re.S) or w in WRAPPER_WORDS:
            k += 1
            continue
        if b in OPT_WITH_ARG:
            k += 1
            if b == "uv":
                if k < len(words) and words[k] == "run":
                    k += 1
                else:
                    return k - 1
            while k < len(words) and (words[k].startswith("-") or re.fullmatch(r"[A-Za-z_]\w*=.*", words[k], re.S)):
                k += 2 if words[k] in OPT_WITH_ARG[b] else 1
            if b == "timeout" and k < len(words):
                k += 1  # the duration
            continue
        break
    return k


def code_text(words: list[Word]) -> str:
    return " ".join('""' if w.prose else w.text for w in words)


# ---------- paths ----------

SAFE_ENV = ("HOME", "TMPDIR", "CLAUDE_PROJECT_DIR", "FLEET_ROOT", "FLEET_WORKTREE", "USER")


def expand(text: str, env: dict, cwd: str | None) -> list[str]:
    """Candidate values of a shell word after ~ and $VAR expansion. Unknown variables stay as $NAME."""
    if text == "~" or text.startswith("~/"):
        text = HOME + text[1:]
    outs = [text]
    for _ in range(4):
        nxt, changed = [], False
        for t in outs:
            m = re.search(r"\$\{?([A-Za-z_]\w*)\}?", t)
            vals = None
            if m:
                name = m.group(1)
                if name in env:
                    vals = env[name]
                elif name == "PWD" and cwd:
                    vals = [cwd]
                elif name in SAFE_ENV and os.environ.get(name):
                    vals = [os.environ[name]]
            if m and vals is not None:
                changed = True
                nxt += [t[:m.start()] + v + t[m.end():] for v in vals]
            else:
                nxt.append(t)
        outs = nxt[:32]
        if not changed:
            break
    return outs


def unresolved(text: str) -> bool:
    return "$" in text or "`" in text


def absolute(text: str, base: str | None) -> str | None:
    if text.startswith("/"):
        return os.path.realpath(text)
    if base is None:
        return None
    return os.path.realpath(os.path.join(base, text))


def rel_to_root(p: str) -> str | None:
    for r in ROOTS:
        if p == r:
            return ""
        if p.startswith(r + "/"):
            return p[len(r) + 1:]
    return None


def path_problem(text: str, cwd: str | None, env: dict, also_roots: bool = False) -> str | None:
    """Why writing to this shell word is not allowed, or None."""
    for cand in expand(text, env, cwd):
        if not cand or cand.startswith("/dev/"):
            continue
        if unresolved(cand):
            if LOCKED_LOOSE.search(cand):
                return LOCKED_MSG.format(target=text)
            if STATE_LOOSE.search(cand):
                return LOG_MSG if "jsonl" in cand else BOARD_MSG
            continue
        bases = [cwd] + (ROOTS if also_roots or cwd is None else [])
        for base in bases:
            p = absolute(cand, base)
            if p is None:
                continue
            rel = rel_to_root(p)
            if (rel is not None and LOCKED_REL.search(rel)) or \
                    (LOCKED_ANYWHERE.search(p) and not p.startswith(tuple(r + "/" for r in TEMP_ROOTS))):
                return LOCKED_MSG.format(target=text)
            if rel is not None and STATE_LOG.search(rel):
                return LOG_MSG
            if rel is not None and STATE_BOARD.search(rel):
                return BOARD_MSG
            if cand.startswith("/"):
                break
    return None


def temp_ok(text: str, cwd: str | None, env: dict) -> bool:
    """rm -rf is allowed only when the target is inside a temp or review scratch folder (the user, 2026-12-03)."""
    for cand in expand(text, env, cwd):
        if unresolved(cand):
            return False
        p = absolute(cand, cwd)
        if p is None:
            return False
        ok = False
        for r in TEMP_ROOTS + [os.path.join(x, "out", "tmp") for x in ROOTS]:
            if p.startswith(r + "/"):
                first = p[len(r) + 1:].split("/")[0]
                ok = bool(first) and not re.fullmatch(r"[*?\[\].]+", first)
                break
        for x in ROOTS:
            w = os.path.join(x, "work") + "/"
            if p.startswith(w) and SCRATCH_WORK.match(p[len(w):]):
                ok = True
        # A Python __pycache__ folder anywhere outside the locked paths (the user, 2026-12-03).
        pn = os.path.normpath(p)
        if (os.path.basename(pn) == "__pycache__" and not re.search(r"[*?\[\]]", pn)
                and path_problem(os.path.dirname(pn), None, {}) is None
                and not LOCKED_ANYWHERE.search(pn)):
            ok = True
        if not ok:
            return False
    return True


def nonopts(args: list[str]) -> list[str]:
    out, after = [], False
    for a in args:
        if after or not a.startswith("-") or a == "-":
            out.append(a)
        elif a == "--":
            after = True
    return out


def write_targets(name: str, args: list[str]) -> list[str]:
    """Paths a command writes to, besides its redirects."""
    plain = nonopts(args)
    if name == "tee":
        return plain
    if name in ("cp", "ln", "install", "rsync", "ditto", "gcp"):
        for k, a in enumerate(args):
            if a == "-t" and k + 1 < len(args):
                return [args[k + 1]]
            if a.startswith("--target-directory="):
                return [a.split("=", 1)[1]]
        return plain[-1:] if len(plain) >= 2 or name == "ln" else []
    if name in ("mv", "rm", "unlink", "rmdir", "shred", "srm", "touch"):
        return plain
    if name == "truncate":
        out, k = [], 0
        while k < len(args):
            if args[k] in ("-s", "-r", "--size", "--reference"):
                k += 2
                continue
            if not args[k].startswith("-"):
                out.append(args[k])
            k += 1
        return out
    if name in ("chmod", "chown", "chgrp", "chflags", "xattr"):
        return plain[1:]
    if name in ("sed", "gsed"):
        if not any(re.fullmatch(r"-[a-zA-Z]*i.*", a) or a.startswith("--in-place") for a in args):
            return []
        files, script, k = [], False, 0
        while k < len(args):
            a = args[k]
            if a in ("-e", "-f", "--expression", "--file"):
                script, k = True, k + 2
                continue
            if a == "-i" and k + 1 < len(args) and (args[k + 1] == "" or args[k + 1].startswith(".")):
                k += 2
                continue
            if not a.startswith("-"):
                files.append(a)
            k += 1
        return files if script else files[1:]
    if name == "perl":
        if not any(re.fullmatch(r"-\w*i.*", a) for a in args if a.startswith("-") and not a.startswith("--")):
            return []
        files, script, k = [], False, 0
        while k < len(args):
            a = args[k]
            if a in ("-e", "-E"):
                script, k = True, k + 2
                continue
            if not a.startswith("-"):
                files.append(a)
            k += 1
        return files if script else files[1:]
    if name == "dd":
        return [a[3:] for a in args if a.startswith("of=")]
    if name == "curl":
        return [args[k + 1] for k, a in enumerate(args[:-1]) if a in ("-o", "--output")]
    if name == "wget":
        return [args[k + 1] for k, a in enumerate(args[:-1]) if a in ("-O", "--output-document")]
    return []


# ---------- code fed to an interpreter ----------

LITERAL = re.compile(r"(?s)[rbfuRBFU]{0,2}('{3}|\"{3}|'|\"|`)(.*?)(?<!\\)\1")
CALL_ALL = re.compile(r"(?:\b(?:os\.(?:remove|unlink|rmdir|removedirs|truncate|chmod|chown|rename|replace|symlink|link)"
                      r"|shutil\.rmtree|File\.(?:write|delete|rename|unlink)|unlink)"
                      r"|\.(?:promises\.)?(?:writeFile|appendFile|rm|rmdir|unlink|truncate|rename|symlink)(?:Sync)?)\s*\(")
CALL_DEST = re.compile(r"(?:\bshutil\.(?:copy2?|copyfile|copytree|move)|\.(?:promises\.)?(?:copyFile|cp)(?:Sync)?)\s*\(")
CALL_OPEN = re.compile(r"(?<![\w.])(?:io\.|codecs\.)?open\s*\(")
METHOD = re.compile(r"\.(?:write_text|write_bytes|unlink|touch|rename|symlink_to|hardlink_to|rmdir)\s*\(")
NOT_IDENT = {"Path", "open", "os", "path", "str", "f", "json", "shutil", "sys", "io", "with", "as", "in", "for",
             "import", "from", "and", "or", "not", "None", "True", "False", "self", "fs", "File", "require"}


def call_args(code: str, i: int) -> list[str]:
    """Top-level arguments of the call whose '(' is at code[i]."""
    args, depth, j, start, n = [], 0, i, i + 1, len(code)
    while j < n:
        c = code[j]
        if c in "'\"`":
            m = LITERAL.match(code, j)
            j = m.end() if m else j + 1
            continue
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
            if depth == 0:
                args.append(code[start:j])
                return [a.strip() for a in args]
        elif c == "," and depth == 1:
            args.append(code[start:j])
            start = j + 1
        j += 1
    args.append(code[start:])
    return [a.strip() for a in args]


def target_exprs(code: str) -> list[str]:
    out = []
    for m in CALL_ALL.finditer(code):
        out += call_args(code, m.end() - 1)
    for m in CALL_DEST.finditer(code):
        out += call_args(code, m.end() - 1)[1:2]
    for m in CALL_OPEN.finditer(code):
        args = call_args(code, m.end() - 1)
        modes = [a for a in args[1:] if not re.match(r"\w+\s*=(?!=)", a) or a.startswith("mode")]
        mode = " ".join(lit for _, lit in LITERAL.findall(" ".join(modes[:1])))
        if re.search(r"[wax+>]", mode):
            out += [a for a in args if not a.startswith(("encoding", "newline", "errors", "buffering"))]
    for m in METHOD.finditer(code):
        line_start = code.rfind("\n", 0, m.start()) + 1
        left = code[line_start:m.start()]
        out.append(re.split(r"(?<![=!<>])=(?!=)|;|\bwith\b|\breturn\b", left)[-1])
    return out


def with_definitions(expr: str, code: str, depth: int = 2) -> str:
    """The expression plus the lines that define the names in it (two levels)."""
    text, seen, todo = expr, set(), [expr]
    for _ in range(depth):
        nxt = []
        for t in todo:
            bare = LITERAL.sub(" ", t)
            for name in set(re.findall(r"(?<![\w.])([A-Za-z_]\w*)\b", bare)) - NOT_IDENT - seen:
                seen.add(name)
                pat = re.compile(rf"(?m)^.*(\b{name}\s*(?<![=!<>])=(?!=)|\bfor\b[^\n:]*\b{name}\b[^\n:]*\bin\b|\bas\s+{name}\b).*$")
                for d in pat.finditer(code):
                    nxt.append(d.group(0))
        text += "\n" + "\n".join(nxt)
        todo = nxt
    return text


def literal_paths(text: str) -> list[str]:
    out = []
    for line in text.split("\n"):
        lits = [re.sub(r"^\$?\{[^}]*\}/?", "", lit) for _, lit in LITERAL.findall(line)]
        lits = [x for x in lits if x and "\n" not in x and len(x) < 300]
        out += lits
        # ROOT + "/state/board.json": the tail of a joined path, read against the fleet root
        out += [x.lstrip("/") for x in lits if x.startswith("/") and not x.startswith(("/Users", "/private", "/tmp"))]
        if len(lits) > 1:
            out.append("/".join(x.strip("/") if k else x.rstrip("/") for k, x in enumerate(lits)))
    return out


def code_problem(code: str, cwd: str | None, ctx: dict, depth: int) -> str | None:
    for expr in target_exprs(code):
        for cand in literal_paths(with_definitions(expr, code)):
            if re.search(r"\s", cand.strip()):
                continue
            why = path_problem(cand.strip(), cwd, {}, also_roots=True)
            if why:
                return why
    if SHELLOUT.search(code):
        if SECRET_NAMES.search(code):
            return "Fleet policy: code that shells out may not read fleet secrets or bot tokens (scripts in bin/ only)."
        shell_strings = [lit for _, lit in LITERAL.findall(code)]
        for m in re.finditer(r"\[\s*(?:[rbf]?(['\"])[^'\"\n]*\1\s*,\s*)+[rbf]?(['\"])[^'\"\n]*\2\s*,?\s*\]", code):
            shell_strings.append(" ".join(lit for _, lit in LITERAL.findall(m.group(0))))
        for s in shell_strings:
            why = bash_problem(s, cwd, ctx, depth + 1)
            if why:
                return why
    return None


# ---------- git ----------

def git_problem(args: list[str], cwd: str | None, env: dict, ctx: dict) -> str | None:
    dirs, k = [cwd], 0
    while k < len(args) and args[k].startswith("-"):
        if args[k] == "-C" and k + 1 < len(args):
            dirs.append(absolute(expand(args[k + 1], env, cwd)[0], dirs[-1]))
            k += 2
            continue
        k += 2 if args[k] in ("-c", "--git-dir", "--work-tree", "--namespace") else 1
    if k >= len(args):
        return None
    sub, rest, where = args[k], args[k + 1:], dirs[-1]
    role, worktree, branch = ctx["role"], ctx["worktree"], ctx["branch"]

    if role == "implementer":
        for d in dirs[1:]:
            if not worktree or d is None or not inside(d, worktree):
                return "Fleet policy: implementers run git only in their own worktree."
        if sub == "worktree":
            return "Fleet policy: implementers cannot run git worktree."
        if sub == "branch" and any(re.fullmatch(r"-[a-zA-Z]*[dDmMcCf][a-zA-Z]*", a) or
                                   a in ("--delete", "--move", "--copy", "--force") for a in rest):
            return "Fleet policy: implementers cannot run branch rename or delete."
        if sub in ("checkout", "switch"):
            if any(a in ("-b", "-B", "-c", "-C") for a in rest) or (rest and branch not in rest and not rest[0].startswith("-")):
                return f"Fleet policy: implementers stay on {branch or 'their branch'}."
        if sub == "commit" and branch:
            r = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=where or None, capture_output=True, text=True)
            if r.returncode == 0 and r.stdout.strip() != branch:
                return f"Fleet policy: commit only on {branch}, not {r.stdout.strip()}."

    if sub == "push":
        return "Fleet policy: blocked git push. Put it in a card for the user instead."
    destructive = (
        (sub == "reset" and "--hard" in rest)
        or (sub == "clean" and any(re.fullmatch(r"-[a-zA-Z]*f[a-zA-Z]*", a) or a == "--force" for a in rest))
        or (sub == "branch" and ("-D" in rest or ("--delete" in rest and ("--force" in rest or "-f" in rest)))
            # The user, 2026-11-30: the chief may delete its own fleet/ task branches.
            and not all(a.startswith("fleet/") for a in nonopts(rest)))
        or (sub == "checkout" and "--" in rest)
        or sub == "restore"
    )
    # Inside its own worktree the work belongs to the task (rules audit C3).
    if destructive and not (role == "implementer" and worktree and where and inside(where, worktree)):
        return "Fleet policy: blocked destructive git command. Put it in a card for the user instead."
    if sub == "worktree" and rest[:1] == ["remove"]:
        for a in nonopts(rest[1:]):
            p = absolute(expand(a, env, where)[0], where) or ""
            rel = p[len(os.path.join(FLEET_HOME, "work")) + 1:] if p.startswith(os.path.join(FLEET_HOME, "work") + "/") else ""
            if not rel or "/" in rel or not (TASK_WORK.fullmatch(rel) or SCRATCH_WORK.fullmatch(rel)):
                return "Fleet policy: blocked worktree removal outside ~/fleet/work. Put it in a card for the user instead."
    return None


# ---------- one Bash command ----------

def inside(path: str, root: str) -> bool:
    p, r = os.path.realpath(path), os.path.realpath(root)
    return p == r or p.startswith(r + os.sep)


def bash_problem(command: str, cwd: str | None, ctx: dict, depth: int = 0) -> str | None:
    """Why this Bash command is not allowed, or None."""
    if depth > 5:
        return None
    env: dict[str, list[str]] = {}
    role = ctx["role"]
    for cmd in parse(command):
        texts = [w.text for w in cmd.words]
        k = unwrap(texts)
        # Variables the later commands use: X=..., export X=..., for X in ...
        if k >= len(texts) or texts[0] in ("export", "local", "declare", "readonly"):
            for t in texts:
                m = re.fullmatch(r"([A-Za-z_]\w*)=(.*)", t, re.S)
                if m:
                    val = m.group(2)
                    mk = re.fullmatch(r"\$\(mktemp\b(.*)\)", val, re.S)
                    if mk:
                        tpl = [a for a in mk.group(1).split() if not a.startswith("-")]
                        base = os.path.dirname(tpl[-1]) if tpl and "/" in tpl[-1] else "/private/tmp"
                        env[m.group(1)] = [base + "/mktemp.XXXX"]
                    else:
                        env[m.group(1)] = expand(val, env, cwd)
        argv, words = texts[k:], cmd.words[k:]
        name = os.path.basename(argv[0]) if argv else ""
        args = argv[1:]
        if name == "for" and len(args) >= 2 and args[1] == "in":
            env[args[0]] = [v for a in args[2:] for v in expand(a, env, cwd)]
            continue
        if name in ("cd", "pushd"):
            dest = args[0] if args else HOME
            vals = expand(dest, env, cwd)
            cwd = None if dest == "-" or unresolved(vals[0]) else absolute(vals[0], cwd)
            continue
        code = code_text(words)

        # Writes to locked files and the state logs. Reads are always allowed.
        for op, w in cmd.redirs:
            if ">" in op:
                why = path_problem(w.text, cwd, env)
                if why:
                    return why
                if role == "implementer":
                    why = implementer_write(w.text, cwd, env, ctx)
                    if why:
                        return why
        for t in write_targets(name, args):
            why = path_problem(t, cwd, env)
            if why:
                return why

        if name == "rm" and any(re.fullmatch(r"-[a-zA-Z]*[rR][a-zA-Z]*", a) or a == "--recursive" for a in args) \
                and any(re.fullmatch(r"-[a-zA-Z]*f[a-zA-Z]*", a) or a == "--force" for a in args):
            if not all(temp_ok(t, cwd, env) for t in nonopts(args)):
                return ("Fleet policy: blocked rm -rf outside the temp folders (/tmp, /private/var/folders, "
                        "out/tmp, work/review-*). Put it in a card for the user instead.")
        if name == "git":
            why = git_problem(args, cwd, env, ctx)
            if why:
                return why
        for pattern, label in BASH_RULES:
            if re.search(pattern, code):
                return f"Fleet policy: blocked {label}. Put it in a card for the user instead."

        # Secrets (rules audit D5 to D8). Scripts read them at run time, the model never does.
        script = next((a for a in args if not a.startswith("-")), "") if CODERS.fullmatch(name) or SHELLS.fullmatch(name) else ""
        if name == "fleet-secret" or os.path.basename(script) == "fleet-secret":
            return "Fleet policy: blocked fleet secret read (scripts only). Put it in a card for the user instead."
        if name == "security":
            sub = args[0] if args else ""
            if (re.fullmatch(r"find-(generic|internet)-password", sub) and any(a in ("-w", "-g") for a in args)) \
                    or sub in ("dump-keychain", "export") or any(re.search(r"fleet-slack-bot|fleet-1password", a) for a in args):
                return "Fleet policy: blocked keychain read. Put it in a card for the user instead."
        if name == "op" and not all(a in ("--version", "-v", "--help", "-h", "help") for a in args):
            return "Fleet policy: blocked 1Password CLI. Put it in a card for the user instead."
        if name in ("sudo", "osascript") or (name == "launchctl" and (args[:1] or [""])[0] not in
                                             ("list", "print", "print-disabled", "blame", "version", "help")):
            return "Fleet policy: blocked system change. Put it in a card for the user instead."
        if role == "chief" and (name == "tasks" or os.path.basename(script) == "tasks"):
            rest = args[args.index(script) + 1:] if script else args
            if rest[:1] and rest[0] in ("approve", "push", "start", "cancel"):
                return "Fleet policy: approve, push, start and cancel are the user's board actions. Put the task on a card instead."

        if role == "implementer":
            for pattern, label in IMPLEMENTER_BASH:
                if re.search(pattern, code):
                    return f"Fleet policy: implementers cannot run {label}."

        # Code run by an interpreter: -c/-e strings and heredocs on stdin.
        stdin = list(cmd.heredocs) + (cmd.pipe_from.heredocs if cmd.pipe_from and not cmd.heredocs else [])
        if SHELLS.fullmatch(name):
            sources = [args[j + 1] for j, a in enumerate(args[:-1]) if re.fullmatch(r"-[a-z]*c", a)]
            if not script or script == "-" or sources:
                sources += stdin
            for src in sources:
                why = bash_problem(src, cwd, ctx, depth + 1)
                if why:
                    return why
        elif CODERS.fullmatch(name):
            sources = [args[j + 1] for j, a in enumerate(args[:-1]) if a in ("-c", "-e", "-E", "--eval", "-p")
                       or re.fullmatch(r"-\w*[eE]", a)]
            if not sources and (not script or script == "-"):
                sources = stdin
            for src in sources:
                why = code_problem(src, cwd, ctx, depth)
                if why:
                    return why
        elif name == "eval":
            why = bash_problem(" ".join(args), cwd, ctx, depth + 1)
            if why:
                return why
        elif name == "find":
            for j, a in enumerate(args):
                if a in ("-exec", "-execdir", "-ok", "-okdir"):
                    end = next((x for x in range(j + 1, len(args)) if args[x] in (";", "+")), len(args))
                    why = bash_problem(" ".join(args[j + 1:end]), cwd, ctx, depth + 1)
                    if why:
                        return why
    return None


# ---------- implementers ----------

READ_VERBS = ("get_", "list_", "search_", "read_", "fetch", "query", "find", "whoami", "digest", "download_")
IMPLEMENTER_BASH = [
    (r"\bbin/tasks\s+(approve|push|send-back|cancel|start|new|assign|repos-sync)\b", "a task action that belongs to the user or the dispatcher"),
    (r"\bgh\s+(pr|issue|release|repo|workflow|run|secret|variable|label|gist)\s+(?!view|list|diff|checks|status)\S", "gh write"),
]


def scratchpad() -> str:
    return f"/private/tmp/claude-{os.getuid()}"


def implementer_write(text: str, cwd: str | None, env: dict, ctx: dict) -> str | None:
    worktree = ctx["worktree"]
    for cand in expand(text, env, cwd):
        p = absolute(cand, cwd) if not unresolved(cand) else None
        if p is None:
            return "Fleet policy: implementers write files only inside their worktree."
        if not ((worktree and inside(p, worktree)) or p in ctx["own_files"]
                or p.startswith(("/dev/", "/private/tmp/", "/private/var/folders/"))):
            return "Fleet policy: implementers write files only inside their worktree."
    return None


def implementer_ctx() -> dict:
    task = os.environ.get("FLEET_TASK", "")
    own = {os.path.join(r, "out", "plans", f"{task}{ext}") for r in ROOTS for ext in (".md", ".result.md")} if task else set()
    return {
        "role": "implementer",
        "worktree": os.environ.get("FLEET_WORKTREE", ""),
        "branch": os.environ.get("FLEET_BRANCH", ""),
        "own_files": {os.path.realpath(p) for p in own},
    }


def implementer_tool_rules(tool: str, tool_input: dict, cwd: str, ctx: dict) -> None:
    worktree = ctx["worktree"]
    if tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        path = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
        path = os.path.join(cwd, path) if path and not os.path.isabs(path) else path
        if not worktree or not (inside(path, worktree) or os.path.realpath(path) in ctx["own_files"]
                                or inside(path, scratchpad())):
            deny(f"Fleet policy: implementers edit only inside {worktree or 'their worktree'}, their session "
                 "scratchpad and their own plan and result files.")
        return
    if tool.startswith("mcp__"):
        if not tool.rsplit("__", 1)[-1].startswith(READ_VERBS):
            deny(f"Fleet policy: implementers cannot write through connectors ({tool}). Put it under Proposals in the result file.")


def main() -> None:
    data = json.load(sys.stdin)
    tool = data.get("tool_name", "")
    tool_input = data.get("tool_input", {}) or {}
    role = os.environ.get("FLEET_ROLE", "")
    ctx = implementer_ctx() if role == "implementer" else {"role": role, "worktree": "", "branch": "", "own_files": set()}

    if tool == CREATE_EVENT:
        if role != "chief":
            deny("Fleet policy: only the chief may create calendar events, and only prep blocks.")
        problem = prep_block_problem(tool_input)
        if problem:
            deny(f"Fleet policy: the chief may only create 15-minute prep blocks. Not allowed because {problem}.")
        sys.exit(0)

    if role == "implementer":
        implementer_tool_rules(tool, tool_input, data.get("cwd", ""), ctx)

    if tool.startswith(GMAIL):
        deny(
            "Fleet policy: the Gmail connector is signed in to a different account, not the user's mailbox. "
            "Use the Superhuman Mail tools to read the user's email."
        )
    if tool == SUPERHUMAN + SUPERHUMAN_NEW_DRAFT and tool_input.get("draft_id"):
        deny(
            "Fleet policy: the fleet may only create new Superhuman drafts. Updating an existing draft "
            "(draft_id) could overwrite one the user wrote, so it is blocked."
        )
    if (tool.startswith(SUPERHUMAN) and tool[len(SUPERHUMAN):] not in SUPERHUMAN_READ
            and tool != SUPERHUMAN + SUPERHUMAN_NEW_DRAFT):
        deny(
            f"Fleet policy: {tool} changes the user's mailbox and is blocked. Put the email in a card as an "
            "email_new or email_reply draft. The user sends it from the board."
        )
    if tool.startswith(LINEAR):
        name = tool[len(LINEAR):]
        if not name.startswith(LINEAR_READ_VERBS):
            if role != "chief" or name not in LINEAR_CHIEF_WRITES:
                deny(
                    f"Fleet policy: {tool} is not an everyday Linear write the chief may make "
                    "(deletes, labels, initiatives, customers, releases, diffs and sharing stay with the user). "
                    "Put it in a card for the user."
                )
            text = "\n".join(strings_in(tool_input))
            for pat in fl.load_config()["secret_patterns"]:
                if re.search(pat, text):
                    deny("Fleet policy: the Linear text looks like it contains a secret. Remove it and try again.")
        sys.exit(0)

    if (tool == "mcp__claude_ai_Slack__slack_add_reaction" and role != "implementer"
            and tool_input.get("channel_id") == fl.load_config().get("slack", {}).get("alert_channel_id")
            and tool_input.get("emoji") == "white_check_mark"):
        sys.exit(0)  # the user, 2026-12-09: mark an alert-channel post handled. Nothing else.

    if tool in BLOCKED_TOOLS or tool in crm_blocked() or tool.startswith(BLOCKED_PREFIXES):
        deny(
            f"Fleet policy: {tool} acts on the user's behalf and is blocked. "
            "Write a card in out/cards/ with the exact action and draft, and close the event as card."
        )

    if tool == "Bash":
        cwd = data.get("cwd") or None
        why = bash_problem(tool_input.get("command", ""), os.path.realpath(cwd) if cwd else None, ctx)
        if why:
            deny(why)
        sys.exit(0)

    if tool in DRAFT_TOOLS:
        cfg = fl.load_config()
        text = "\n".join(strings_in(tool_input))
        for p in cfg["secret_patterns"]:
            if re.search(p, text):
                deny("Fleet policy: the draft looks like it contains a secret. Remove it and try again.")
        hits = sorted({m.group(0) for p in cfg["commitment_patterns"] for m in re.finditer(p, text)})
        if hits:
            deny(
                "Fleet policy: the draft commits the user to something ("
                + ", ".join(repr(h) for h in hits[:5])
                + "). Rewrite it without the commitment, or leave the draft in the card and put the commitment "
                "in the Recommendation for the user to decide."
            )

    sys.exit(0)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as err:  # a crashed hook lets the call through, so fail closed
        deny(f"Fleet policy: the guard could not check this call ({type(err).__name__}: {err}). "
             "Split or simplify the command, or put it in a card for the user.")
