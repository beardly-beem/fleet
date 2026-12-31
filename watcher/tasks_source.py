"""Watcher source for engineering tasks. Plain code, no tokens.

Each run:
  1. Intake: Linear issues labeled fleet:build (assigned to or created by the user) become
     proposed tasks and an eng/build_request event.
  2. Dispatch: approved tasks start while fewer than max_running are running.
  3. PRs: pr_open tasks are checked with gh. CI failures and requested changes become
     events. A merged PR moves the task to merged, and a completed Linear issue to done.
  4. Stalls: running with no status for 2 hours, pr_open with no change for 2 working days.
     Review waits: a plan or a finished task waiting on the user for over 24 hours, once per wait.
  5. Cleanup: worktrees are removed 3 days after done or cancelled.

With act=False (watch.py --dry-run and --seed) it only reports intake and changes nothing.
"""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timedelta, timezone

import fleetlib as fl
import tasks as tk

BUILD_QUERY = """
query($label: String!, $group: String!, $child: String!) {
  issues(first: 50, filter: {
    labels: {some: {or: [
      {name: {eqIgnoreCase: $label}},
      {and: [{name: {eqIgnoreCase: $child}}, {parent: {name: {eqIgnoreCase: $group}}}]}
    ]}},
    state: {type: {nin: ["completed", "canceled"]}},
    or: [{assignee: {isMe: {eq: true}}}, {creator: {isMe: {eq: true}}}]
  }) {
    nodes {
      identifier title url description
      state { type name }
      project { name slugId }
      labels { nodes { name } }
      team { key }
    }
  }
}
"""

ISSUE_STATE = """
query($id: String!) { issue(id: $id) { state { type name } } }
"""

FAILING = {"FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE"}


def item(kind: str, task: dict, title: str, key: str, detail: str = "", source: str = "tasks") -> dict:
    return {
        "source": source,
        "kind": kind,
        "title": f"{task['linear']} ({task['id']}): {title}",
        "url": task.get("pr") or task.get("url", ""),
        "key": key,
        "detail": detail,
    }


# ---------- 1. intake ----------


def intake(act: bool, log) -> list[dict]:
    label = tk.tasks_config().get("build_label", "fleet:build")
    # Match a flat label "fleet:build" or a label group "fleet" with child "build".
    group, _, child = label.partition(":")
    issues = fl.linear_graphql(BUILD_QUERY, {"label": label, "group": group, "child": child or label})["issues"]["nodes"]
    out = []
    for issue in issues:
        if tk.by_linear(issue["identifier"]):
            continue  # one task per issue; a cancelled one is not recreated
        if not act:
            out.append({"source": "eng", "kind": "build_request", "title": f"Build request: {issue['identifier']} {issue['title']}", "url": issue["url"], "key": f"eng|build|{issue['identifier']}"})
            continue
        t = tk.create(issue)
        log(f"tasks: new task {t['id']} from {issue['identifier']}")
        out.append({
            "source": "eng",
            "kind": "build_request",
            "title": (
                f"Build request: {issue['identifier']} {issue['title']} (task {t['id']}, repo {t['repo']}, "
                f"lane {t['lane'] or 'not set'}). Pick the lane, then have it write the plan."
            ),
            "url": issue["url"],
            "key": f"eng|build|{issue['identifier']}",
        })
    return out


# ---------- 2. dispatch ----------


def dispatch(log) -> list[dict]:
    out = []
    limit = tk.tasks_config().get("max_running", 3)
    for t in tk.in_state("approved"):
        if len(tk.in_state("running")) >= limit:
            break
        try:
            tk.start(t["id"])
            log(f"tasks: started {t['id']} ({t['linear']})")
            out.append(item("started", t, f"implementer started in Rex window {t['id']}", f"tasks|started|{t['id']}"))
        except Exception as err:
            log(f"tasks: could not start {t['id']}: {err}")
            out.append(item("dispatch_failed", t, f"could not start: {str(err)[:200]}", f"tasks|dispatch_failed|{t['id']}|{fl.now()[:10]}"))
    return out


# ---------- 3. PRs ----------


def gh_pr(url: str) -> dict:
    r = subprocess.run(
        ["gh", "pr", "view", url, "--json", "state,mergedAt,reviewDecision,statusCheckRollup,headRefOid,updatedAt"],
        capture_output=True, text=True, timeout=60,
    )
    if r.returncode != 0:
        raise RuntimeError(f"gh pr view failed: {r.stderr.strip()[:200]}")
    return json.loads(r.stdout)


def ci_state(rollup: list[dict]) -> str:
    if not rollup:
        return "NONE"
    states = set()
    for c in rollup:
        s = (c.get("conclusion") or c.get("state") or c.get("status") or "").upper()
        states.add(s)
    if states & FAILING:
        return "FAILURE"
    if states - {"SUCCESS", "NEUTRAL", "SKIPPED", "COMPLETED"}:
        return "PENDING"
    return "SUCCESS"


def check_pr(t: dict, pr: dict, log) -> list[dict]:
    out = []
    ci = ci_state(pr.get("statusCheckRollup") or [])
    review = pr.get("reviewDecision") or ""
    sig = f"{pr['state']}|{review}|{ci}|{pr.get('headRefOid')}|{pr.get('updatedAt')}"
    if sig != t.get("pr_sig"):
        tk.set_fields(t["id"], pr_sig=sig, pr_changed_at=fl.now(), pr_ci=ci, pr_review=review)
        if t["state"] == "stalled" and pr["state"] == "OPEN":
            tk.move(t["id"], "pr_open", "watcher", "PR changed after stall")
    if pr["state"] == "MERGED":
        tk.move(t["id"], "merged", "watcher", f"merged at {pr.get('mergedAt')}")
        out.append(item("merged", t, "PR merged", f"tasks|merged|{t['id']}"))
        return out
    if pr["state"] == "CLOSED":
        out.append(item("pr_closed", t, "PR closed without merging. Cancel the task or send it back.", f"tasks|pr_closed|{t['id']}"))
        return out
    if ci == "FAILURE" and t.get("pr_ci") != "FAILURE":
        out.append(item("ci_failed", t, "CI failing on the PR. Send it back with the failing check if the fix is clear.", f"tasks|ci|{t['id']}|{pr.get('headRefOid')}"))
    if review == "CHANGES_REQUESTED" and t.get("pr_review") != "CHANGES_REQUESTED":
        out.append(item("changes_requested", t, "changes requested on the PR", f"tasks|changes|{t['id']}|{pr.get('updatedAt')}"))
    return out


def check_prs(log) -> list[dict]:
    out = []
    for t in tk.in_state("pr_open", "stalled"):
        if not t.get("pr"):
            continue
        try:
            pr = gh_pr(t["pr"])
        except Exception as err:  # one bad PR reference must not fail the source
            log(f"tasks: check_prs {t['id']} ({t['pr']}): {str(err)[:200]}")
            continue
        out += check_pr(t, pr, log)
    return out


def check_merged(log) -> list[dict]:
    out = []
    for t in tk.in_state("merged"):
        try:
            issue = fl.linear_graphql(ISSUE_STATE, {"id": t["linear"]})["issue"]
        except Exception as err:  # one bad lookup (moved or deleted issue) must not fail the source
            out.append(item("needs_linear", t, f"PR merged, but the Linear lookup for {t['linear']} failed: {str(err)[:150]}. "
                            "The issue may have moved teams. Needs a Linear check from the user.", f"tasks|needs_linear|{t['id']}|lookup"))
            continue
        if issue and issue["state"]["type"] == "completed":
            tk.move(t["id"], "done", "watcher", f"Linear {issue['state']['name']}")
            out.append(item("done", t, "done: PR merged and Linear issue completed", f"tasks|done|{t['id']}"))
        else:
            name = issue["state"]["name"] if issue else "unknown"
            out.append(item("needs_linear", t, f"PR merged but the Linear issue is still {name}. Needs a Linear update from the user.", f"tasks|needs_linear|{t['id']}"))
    return out


# ---------- 4. stalls ----------


def check_stalls(log, now: datetime | None = None) -> list[dict]:
    cfg = tk.tasks_config()
    now = now or datetime.now(timezone.utc)
    run_limit = timedelta(hours=cfg.get("stall_running_hours", 2))
    pr_days = cfg.get("stall_pr_working_days", 2)
    out = []
    for t in tk.in_state("running"):
        if tk.age(t["last_activity"], now) > run_limit:
            tk.move(t["id"], "stalled", "watcher", f"no status since {t['last_activity']}")
            out.append(item("stalled", t, f"stalled: no status since {t['last_activity']}. Check its Rex window.", f"tasks|stalled|{t['id']}|{t['last_activity']}"))
    for t in tk.in_state("pr_open"):
        since = t.get("pr_changed_at") or t["last_activity"]
        if tk.working_days_between(fl.parse_ts(since), now) >= pr_days:
            tk.move(t["id"], "stalled", "watcher", f"PR unchanged since {since}")
            out.append(item("stalled", t, f"stalled: PR unchanged since {since}. Nudge a reviewer or send it back.", f"tasks|stalled|{t['id']}|{since}"))
    return out


REVIEW_LABELS = {"plan_ready": "plan approval", "needs_review": "review"}


def review_wait(t: dict) -> tuple[str, str] | None:
    """(waiting state, since) when the task waits on the user, else None.

    A plan waits from its latest "plan ready for review" status while the task is proposed.
    A finished task waits from the moment it entered needs_review.
    """
    if t["state"] == "needs_review":
        return "needs_review", t.get("state_at") or t["last_activity"]
    if t["state"] == "proposed" and t.get("plan"):
        marks = [h["at"] for h in t.get("history", []) if h["kind"] == "status" and h["text"] == "plan ready for review"]
        if marks:
            return "plan_ready", marks[-1]
    return None


def on_hold(t: dict, skip: dict, now: datetime) -> bool:
    """The user's holds: tasks.nudge_skip in config.json maps a task id to {"reason", "until"}.
    No until (or until in the future, YYYY-MM-DD or a full time) means the task gets no nudge."""
    hold = skip.get(t["id"])
    if hold is None:
        return False
    until = (hold or {}).get("until")
    return not until or now < fl.parse_ts(until if "T" in until else until + "T00:00:00Z")


def overdue_reviews(tasks: list[dict], now: datetime, limit: timedelta, skip: dict | None = None) -> list[dict]:
    """One review_overdue item per task whose wait passed the limit. The key names the wait,
    so add_events records it once, and a new wait (after a send-back or a new plan) gets its own."""
    out = []
    for t in tasks:
        if on_hold(t, skip or {}, now):
            continue
        wait = review_wait(t)
        if not wait:
            continue
        state, since = wait
        waited = tk.age(since, now)
        if waited <= limit:
            continue
        hours = int(waited.total_seconds() // 3600)
        out.append(item(
            "review_overdue", t,
            f"waiting on the user's {REVIEW_LABELS[state]} for {hours // 24}d {hours % 24}h (since {since})",
            f"tasks|review_overdue|{t['id']}|{state}|{since}",
        ))
    return out


def check_review_overdue(log, now: datetime | None = None) -> list[dict]:
    cfg = tk.tasks_config()
    limit = timedelta(hours=cfg.get("review_overdue_hours", 24))
    return overdue_reviews(tk.in_state("proposed", "needs_review"), now or datetime.now(timezone.utc), limit,
                           cfg.get("nudge_skip", {}))


# ---------- 5. cleanup ----------


def cleanup(log, now: datetime | None = None) -> list[dict]:
    days = timedelta(days=tk.tasks_config().get("cleanup_days", 3))
    now = now or datetime.now(timezone.utc)
    out = []
    for t in tk.in_state("done", "cancelled"):
        if not t.get("worktree") or t.get("cleaned"):
            continue
        if tk.age(t.get("state_at") or t["last_activity"], now) < days:
            continue
        try:
            tk.remove_worktree(t, delete_branch=t["state"] == "done")
            tk.set_fields(t["id"], cleaned=fl.now())
            log(f"tasks: removed worktree for {t['id']}")
        except Exception as err:
            out.append(item("cleanup_failed", t, f"worktree cleanup failed: {str(err)[:200]}", f"tasks|cleanup|{t['id']}|{fl.now()[:10]}"))
    return out


def poll(log, act: bool = True) -> list[dict]:
    items = intake(act, log)
    if not act:
        return items
    # Each step runs even if an earlier one failed, but a failure still reaches poll_all.
    errors = []
    for step in (dispatch, check_prs, check_merged, check_stalls, check_review_overdue, cleanup):
        try:
            items += step(log)
        except Exception as err:
            errors.append(f"{step.__name__}: {err}")
    if errors:
        fl.add_events(items)  # keep what succeeded before raising
        raise RuntimeError("; ".join(errors))
    return items
