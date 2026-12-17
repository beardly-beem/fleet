#!/usr/bin/env python3
"""Fleet watcher. Runs once per call; launchd calls it on a schedule.

  watch.py            keep the chief alive, poll sources, record new events, wake the chief
  watch.py --digest   record a digest event and wake the chief
  watch.py --fresh    restart the chief in a fresh session (use before the morning digest)
  watch.py --seed     record what exists today as closed "no_effect" so the first real run is quiet
  watch.py --dry-run  poll and print what would be recorded, change nothing

This file is plain code on purpose. It spends no tokens. Claude only wakes when
something new or overdue exists.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import fleetlib as fl  # noqa: E402
import review_comments  # noqa: E402

WATCHER_STATE = fl.STATE / "watcher.json"


def log(msg: str) -> None:
    print(f"{fl.now()} {msg}", flush=True)


def load_wstate() -> dict:
    if WATCHER_STATE.exists():
        return json.loads(WATCHER_STATE.read_text())
    return {}


def save_wstate(s: dict) -> None:
    s["last_run"] = fl.now()  # heartbeat the board shows, so a stopped watcher is visible
    WATCHER_STATE.write_text(json.dumps(s, indent=2))


def sync_repos(ws: dict) -> None:
    """Fetch every clone in tasks.repos every sync_minutes, and fast-forward a clean default branch."""
    import tasks as tk

    every = tk.tasks_config().get("sync_minutes", 30) * 60
    last = fl.parse_ts(ws["repos_synced"]) if ws.get("repos_synced") else None
    if last and (datetime.now(timezone.utc) - last).total_seconds() < every:
        return
    for name, rc in tk.tasks_config().get("repos", {}).items():
        try:
            tk.sync_repo(name)
            path = tk.repo_path(name)
            branch = tk.git("rev-parse", "--abbrev-ref", "HEAD", cwd=path).strip()
            default = rc.get("default_branch", "main")
            if branch == default and not tk.git("status", "--porcelain", cwd=path).strip():
                tk.git("merge", "--ff-only", "--quiet", f"origin/{default}", cwd=path)
        except Exception as err:
            log(f"repos: {name}: {err}")
    ws["repos_synced"] = fl.now()


def record(items: list[dict]) -> list[dict]:
    """Add events under a lock shared with watcher/github_live.py, so the two never record one key twice."""
    with open(fl.STATE / "events-add.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return fl.add_events(items)


def scheduled_event(cfg: dict, ws: dict, kind: str, title: str, key: str, detail: str = "") -> None:
    """Record a scheduled job for the chief and wake it now, unless Kade is out of office."""
    if ooo_active():
        log(f"{kind} skipped: out of office")
        return
    fl.add_events([{"source": "schedule", "kind": kind, "title": title, "key": key, "detail": detail}])
    ensure_chief()
    wake(cfg, ws, force=True)
    save_wstate(ws)


# ---------- sources ----------


def gh_graphql(query: str, **variables: str) -> dict:
    args = ["gh", "api", "graphql", "-f", f"query={query}"]
    for k, v in variables.items():
        args += ["-F", f"{k}={v}"]
    r = subprocess.run(args, capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError(f"gh api graphql failed: {r.stderr.strip()[:300]}")
    return json.loads(r.stdout)["data"]


GH_MINE = """
query {
  viewer {
    login
    pullRequests(states: OPEN, first: 50, orderBy: {field: UPDATED_AT, direction: DESC}) {
      nodes {
        url title isDraft reviewDecision mergeable
        commits(last: 1) { nodes { commit { statusCheckRollup { state } } } }
      }
    }
  }
}
"""

GH_REVIEWS = """
query($q: String!) {
  search(query: $q, type: ISSUE, first: 50) {
    nodes { ... on PullRequest { url title author { login } repository { nameWithOwner } } }
  }
}
"""


def poll_github() -> list[dict]:
    items: list[dict] = []
    mine = gh_graphql(GH_MINE)["viewer"]
    login = mine["login"]
    for pr in mine["pullRequests"]["nodes"]:
        if pr["isDraft"]:
            continue
        commits = pr["commits"]["nodes"]
        rollup = commits[0]["commit"]["statusCheckRollup"] if commits else None
        checks = (rollup or {}).get("state") or "NONE"
        notes = []
        if checks in ("FAILURE", "ERROR"):
            notes.append("CI failing")
        if pr["reviewDecision"] == "CHANGES_REQUESTED":
            notes.append("changes requested")
        if pr["reviewDecision"] == "APPROVED":
            notes.append("approved")
        if pr["mergeable"] == "CONFLICTING":
            notes.append("merge conflict")
        if not notes:
            continue
        # Keyed on the notes, so a PR that stays approved or changes-requested raises one event,
        # not a new one each time CI goes pending and back.
        key = f"gh|mine|{pr['url']}|{'+'.join(notes)}"
        items.append(
            {
                "source": "github",
                "kind": "my_pr",
                "title": f"{pr['title']} ({', '.join(notes)})",
                "url": pr["url"],
                "key": key,
                "notes": notes,
            }
        )

    q = f"is:open is:pr archived:false review-requested:{login}"
    for pr in gh_graphql(GH_REVIEWS, q=q)["search"]["nodes"]:
        if not pr:
            continue
        items.append(
            {
                "source": "github",
                "kind": "review_request",
                "title": f"Review requested: {pr['title']} ({pr['repository']['nameWithOwner']}, by {pr['author']['login']})",
                "url": pr["url"],
                "key": f"gh|review|{pr['url']}",
            }
        )

    org = fl.load_config().get("github", {}).get("org", "")
    if not org:
        return items  # no config github.org: review comments are not polled
    prs = gh_graphql(review_comments.QUERY, q=review_comments.search_query(login, org))["search"]["nodes"]
    now = datetime.now(timezone.utc)
    items += review_comments.events(prs, login, now)
    data = gh_graphql(review_comments.REVIEWED_QUERY, **review_comments.reviewed_search_vars(login, org))
    items += review_comments.reviewed_events(review_comments.reviewed_prs(data), login, now)
    return items


LINEAR_QUERY = """
query {
  viewer {
    id
    assignedIssues(first: 50, filter: {state: {type: {nin: ["completed", "canceled"]}}}) {
      nodes { id identifier title url state { name } creator { id } }
    }
  }
  notifications(first: 30) {
    nodes {
      id type readAt archivedAt
      ... on IssueNotification { issue { identifier title url } }
    }
  }
}
"""


# Shared with bin/tasks, so it lives in fleetlib.
linear_key = fl.linear_key


def poll_linear() -> list[dict]:
    token = linear_key()
    if not token:
        log("linear: no API key (env LINEAR_API_KEY or keychain); skipping")
        return []
    req = urllib.request.Request(
        "https://api.linear.app/graphql",
        data=json.dumps({"query": LINEAR_QUERY}).encode(),
        headers={"Content-Type": "application/json", "Authorization": token},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        body = json.loads(resp.read())
    if body.get("errors"):
        raise RuntimeError(f"linear: {body['errors'][0].get('message')}")
    data = body["data"]
    items: list[dict] = []
    # Weekly review 2026-12-07: "assigned" on issues Kade filed himself (12 of 15) and
    # project update prompts (14 of 14) always closed as noise.
    me = data["viewer"]["id"]
    for iss in data["viewer"]["assignedIssues"]["nodes"]:
        if (iss.get("creator") or {}).get("id") == me:
            continue
        items.append(
            {
                "source": "linear",
                "kind": "assigned",
                "title": f"Assigned: {iss['identifier']} {iss['title']} [{iss['state']['name']}]",
                "url": iss["url"],
                "key": f"linear|assigned|{iss['id']}",
            }
        )
    for n in data["notifications"]["nodes"]:
        if n.get("readAt") or n.get("archivedAt") or n["type"] == "projectUpdatePrompt":
            continue
        issue = n.get("issue") or {}
        title = f"{issue.get('identifier', '')} {issue.get('title', '')}".strip() or n["type"]
        items.append(
            {
                "source": "linear",
                "kind": n["type"],
                "title": f"Linear {n['type']}: {title}",
                "url": issue.get("url", ""),
                "key": f"linear|notif|{n['id']}",
            }
        )
    return items


def poll_promises() -> list[dict]:
    items = []
    now = datetime.now(timezone.utc)
    soon = now + timedelta(hours=fl.load_config().get("promise_warn_hours", 2))
    for p in fl.open_promises():
        due = fl.parse_ts(p["due"])
        if due <= now:
            items.append(
                {
                    "source": "promises",
                    "kind": "promise_overdue",
                    "title": f"Overdue promise to {p['for']}: {p['what']} (due {p['due']}, {p['id']})",
                    "key": f"promise|overdue|{p['id']}",
                }
            )
        elif due <= soon:
            items.append(
                {
                    "source": "promises",
                    "kind": "promise_due",
                    "title": f"Promise due soon to {p['for']}: {p['what']} (due {p['due']}, {p['id']})",
                    "key": f"promise|soon|{p['id']}",
                }
            )
    return items


def poll_slack() -> list[dict]:
    if not in_wake_hours(fl.load_config()):
        return []  # Slack polls cost tokens, so they only run in wake hours
    import slack_source

    return slack_source.poll(log)


def poll_calendar() -> list[dict]:
    if not in_wake_hours(fl.load_config()):
        return []  # calendar polls cost tokens, so they only run in wake hours
    import calendar_source

    return calendar_source.poll(log)


# False for --dry-run and --seed, so the tasks source only reports and changes nothing.
ACT = True


def poll_tasks() -> list[dict]:
    import tasks_source

    return tasks_source.poll(log, act=ACT)


def poll_mail() -> list[dict]:
    if not in_wake_hours(fl.load_config()):
        return []  # mail polls cost tokens, so they only run in wake hours
    import mail_source

    return mail_source.poll(log)


SOURCES = {
    "mail": poll_mail,
    "github": poll_github,
    "linear": poll_linear,
    "promises": poll_promises,
    "slack": poll_slack,
    "calendar": poll_calendar,
    "tasks": poll_tasks,
}


FAIL_ALERT_AFTER = 3

# Sources that run through headless Claude connectors. When headless Claude loses its
# sign-in, every call in each of them times out.
CONNECTOR_SOURCES = ("mail", "slack", "calendar")
SIGNIN_WINDOW_MIN = 20


def all_calls_timed_out(err: Exception) -> bool:
    parts = str(err).split(" || ")
    return all(p.rstrip().endswith("timed out") for p in parts)


def signin_lost(ws: dict, name: str, err: Exception) -> dict | None:
    """Return one sign-in event once two connector sources time out on every call within 20 minutes."""
    timeouts = ws.setdefault("connector_timeouts", {})
    if name not in CONNECTOR_SOURCES or not all_calls_timed_out(err):
        timeouts.pop(name, None)
        return None
    now = datetime.now(timezone.utc)
    timeouts[name] = now.isoformat()
    recent = [
        n for n, t in timeouts.items()
        if (now - datetime.fromisoformat(t)).total_seconds() <= SIGNIN_WINDOW_MIN * 60
    ]
    today = fl.now()[:10]
    if len(recent) < 2 or ws.get("signin_raised") == today:
        return None
    ws["signin_raised"] = today
    return {
        "source": "watcher",
        "kind": "source_failing",
        "title": (
            f"Headless Claude probably lost its sign-in: every connector call in {', '.join(sorted(recent))} "
            "timed out. Ask Kade to run claude, then /login. Slack, mail and calendar events wait until then."
        ),
        "key": f"signin|{today}",
    }


def poll_all(ws: dict | None = None) -> list[dict]:
    """Poll every source. With ws, count failures and raise a source_failing event after 3 in a row,
    or one sign-in event as soon as two connector sources time out on every call."""
    items: list[dict] = []
    fails = ws.setdefault("failures", {}) if ws is not None else {}
    for name in fl.load_config()["sources"]:
        try:
            items += SOURCES[name]()
            fails.pop(name, None)
            if ws is not None:
                ws.setdefault("connector_timeouts", {}).pop(name, None)
        except Exception as err:  # one broken source must not stop the others
            log(f"{name}: {err}")
            if ws is None:
                continue
            fails[name] = fails.get(name, 0) + 1
            signin = signin_lost(ws, name, err)
            if signin:
                items.append(signin)
            # Once the sign-in event is out, a timeout-only failure adds no per-source event today.
            if name in ws.get("connector_timeouts", {}) and ws.get("signin_raised") == fl.now()[:10]:
                continue
            if fails[name] >= FAIL_ALERT_AFTER:
                items.append(
                    {
                        "source": "watcher",
                        "kind": "source_failing",
                        "title": f"{name} has failed {fails[name]} runs in a row, so its events are not arriving: {str(err)[:200]}",
                        "key": f"fail|{name}|{fl.now()[:10]}",
                    }
                )
    return items


def ooo_active() -> bool:
    try:
        import calendar_source

        return calendar_source.ooo_now()
    except Exception as err:
        log(f"ooo check failed: {err}")
        return False


# ---------- waking ----------


def in_wake_hours(cfg: dict) -> bool:
    local = datetime.now()
    start, end = cfg["wake_hours"]
    return local.weekday() in cfg["wake_weekdays"] and start <= local.hour < end


def ensure_chief(fresh: bool = False) -> None:
    if fl.chief_window():
        return
    log(f"chief not running; {fl.start_chief(fresh=fresh)}")


def describe_new(new: list[dict]) -> str:
    kinds: dict[str, int] = {}
    for e in new:
        kinds[e["kind"]] = kinds.get(e["kind"], 0) + 1
    return f"{len(new)} new event(s): " + ", ".join(f"{v} {k}" for k, v in kinds.items()) + "."


def wake(cfg: dict, ws: dict, force: bool = False) -> None:
    """Deliver undelivered events, and nag about delivered ones left open too long."""
    if not force and not in_wake_hours(cfg):
        return
    if ooo_active():
        return  # out of office: keep recording, deliver when Kade is back
    open_evs = fl.open_events()
    new = [e for e in open_evs if not e["delivered_at"]]
    renag_after = timedelta(minutes=cfg["renag_minutes"])
    now = datetime.now(timezone.utc)
    stale = [e for e in open_evs if e["delivered_at"] and now - fl.parse_ts(e["delivered_at"]) > renag_after]
    last_nag = fl.parse_ts(ws["last_nag"]) if ws.get("last_nag") else None
    nag_due = stale and (last_nag is None or now - last_nag > renag_after)

    if not new and not nag_due:
        return
    ensure_chief()
    parts = ["[watcher]"]
    if new:
        parts.append(describe_new(new))
    if stale:
        parts.append(f"{len(stale)} delivered event(s) still open over {cfg['renag_minutes']} min.")
    parts.append("Run bin/events open and close every one with a disposition.")
    if fl.wake_chief(" ".join(parts)):
        fl.mark_delivered([e["id"] for e in new])
        ws["last_nag"] = fl.now()
        log(" ".join(parts))
    else:
        log("could not reach the chief window; will retry next run")


# ---------- main ----------


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--digest", action="store_true")
    ap.add_argument("--sweep", action="store_true", help="5:30pm commitment sweep")
    ap.add_argument("--weekly", action="store_true", help="Friday self-review")
    ap.add_argument("--usage", action="store_true", help="weekday usage digest")
    ap.add_argument("--dashboard", action="store_true", help="Monday 1.5x dashboard build")
    ap.add_argument("--nightly", action="store_true", help="6pm memory pass")
    ap.add_argument("--fresh", action="store_true")
    ap.add_argument("--seed", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    fl.STATE.mkdir(parents=True, exist_ok=True)
    lock = open(fl.STATE / "watcher.lock", "w")
    # A scheduled job (digest, sweep, usage...) waits for a running poll instead of being dropped.
    # On 2026-12-03 the 8am digest hit a slow poll, exited, and Kade got no Quest log.
    scheduled = any((args.digest, args.sweep, args.weekly, args.usage, args.dashboard, args.nightly))
    deadline = time.time() + (15 * 60 if scheduled else 0)
    while True:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            if time.time() >= deadline:
                log("another watcher run is in progress; exiting" + (" (scheduled job dropped after 15 min)" if scheduled else ""))
                return
            time.sleep(10)

    cfg = fl.load_config()
    ws = load_wstate()

    global ACT
    ACT = not (args.dry_run or args.seed)

    if args.dry_run:
        known = fl.seen_keys()
        for it in poll_all():
            mark = "seen" if it["key"] in known else "NEW "
            print(f"{mark} [{it['source']}/{it['kind']}] {it['title']} {it.get('url', '')}")
        return

    if args.seed:
        added = fl.add_events(poll_all())
        for e in added:
            fl.mark_delivered([e["id"]])
            fl.close_event(e["id"], "no_effect", "baseline from --seed")
        log(f"seeded {len(added)} existing item(s) as closed")
        return

    if args.fresh:
        # Never cut off a turn or a running subagent: wait up to 15 minutes, else keep the session.
        if fl.wait_until_idle(max_seconds=900):
            fl.stop_chief()
            log(f"fresh start: {fl.start_chief(fresh=True)}")
        else:
            log("fresh start skipped: the chief was still working after 15 minutes")

    if args.digest:
        label = datetime.now().strftime("%Y-%m-%d %H:00")
        scheduled_event(cfg, ws, "digest", f"Digest due ({label}). Follow docs/jobs/digest.md.", f"digest|{label}")
        return

    if args.sweep:
        label = datetime.now().strftime("%Y-%m-%d")
        scheduled_event(
            cfg, ws, "commitment_sweep",
            f"Commitment sweep for {label}. Follow docs/jobs/commitment-sweep.md.",
            f"sweep|{label}",
        )
        return

    if args.weekly:
        label = datetime.now().strftime("%Y-%m-%d")
        scheduled_event(
            cfg, ws, "weekly_review",
            f"Weekly self-review for the week ending {label}. Follow docs/jobs/weekly-review.md.",
            f"weekly|{label}",
        )
        return

    if args.usage:
        label = datetime.now().strftime("%Y-%m-%d")
        scheduled_event(
            cfg, ws, "usage_digest",
            f"Weekday usage digest for {label}. Follow docs/jobs/usage-digest.md.",
            f"usage|{label}",
        )
        return

    if args.dashboard:
        # Monday 1.5x dashboard build. Runs even when Kade is out of office.
        label = datetime.now().strftime("%Y-%m-%d")
        added = fl.add_events([{
            "source": "schedule", "kind": "weekly_dashboard",
            "title": f"Monday 1.5x dashboard build ({label}). Follow docs/jobs/monday-dashboard.md.",
            "key": f"dashboard|{label}",
        }])
        ensure_chief()
        if added:
            fl.mark_delivered([e["id"] for e in added])
            fl.wake_chief("[watcher] 1 new event: weekly_dashboard. Run bin/events open and close every one with a disposition.")
        log(f"dashboard trigger: {len(added)} event(s)")
        return

    if args.nightly:
        label = datetime.now().strftime("%Y-%m-%d")
        scheduled_event(
            cfg, ws, "nightly_memory",
            f"Nightly memory pass for {label}. Follow docs/jobs/nightly-memory.md.",
            f"nightly|{label}",
        )
        return

    ensure_chief()
    added = record(poll_all(ws))
    if added:
        log(f"recorded {len(added)} new event(s)")
    wake(cfg, ws)
    sync_repos(ws)
    save_wstate(ws)


if __name__ == "__main__":
    main()
