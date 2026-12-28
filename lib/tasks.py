"""Task ledger for engineering work: one record per Linear issue an agent implements.

state/tasks.jsonl is append-only. Current state comes from replaying it. Every state
change goes through move(), which refuses any move not in TRANSITIONS.

Record types:
  task    a new task (all starting fields)
  move    a state change, with who made it and a note
  status  a status line from the implementer (updates last_activity)
  set     internal field updates (repo, lane, worktree, PR tracking) with no state change
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import fleetlib as fl

TASKS = fl.STATE / "tasks.jsonl"
WORK = fl.ROOT / "work"
PLANS = fl.ROOT / "out" / "plans"
PR_BODIES = fl.STATE / "pr_bodies"
AGENTS_DIR = fl.ROOT / ".claude" / "agents"
IMPLEMENTER_SETTINGS = fl.ROOT / "hooks" / "implementer-settings.json"
TASKS_BIN = fl.ROOT / "bin" / "tasks"

STATES = ("proposed", "approved", "running", "needs_review", "pr_open", "merged", "done", "cancelled", "stalled")
TERMINAL = ("done", "cancelled")
TRANSITIONS = {
    "proposed": {"approved"},
    "approved": {"running"},
    "running": {"needs_review", "stalled"},
    "needs_review": {"pr_open", "running"},
    "pr_open": {"merged", "stalled", "running"},
    "merged": {"done"},
    # A stalled task resumes where it was: running again on a status write or send-back,
    # pr_open again when its PR changes, merged when its PR merges.
    "stalled": {"running", "pr_open", "merged"},
}
LANES = ("lane-graph", "lane-sync", "lane-platform", "lane-surfaces", "lane-tools")

LINEAR_ISSUE = """
query($id: String!) {
  issue(id: $id) {
    identifier title url description
    state { type name }
    project { name slugId }
    labels { nodes { name } }
    team { key }
  }
}
"""


def tasks_config() -> dict:
    return fl.load_config().get("tasks", {})


def repo_config(name: str) -> dict:
    repos = tasks_config().get("repos", {})
    if name not in repos:
        raise ValueError(f"unknown repo {name!r}; known: {', '.join(repos)}")
    return repos[name]


# ---------- replay ----------


def task_state() -> dict[str, dict]:
    tasks: dict[str, dict] = {}
    for r in fl._read(TASKS):
        t, tid = r.get("type"), r.get("id")
        if t == "task":
            tasks[tid] = {k: v for k, v in r.items() if k != "type"}
            tasks[tid]["history"] = [{"at": r["at"], "kind": "created", "text": f"created from {r['linear']}"}]
            continue
        task = tasks.get(tid)
        if task is None:
            continue
        if t == "move":
            task["history"].append({"at": r["at"], "kind": "move", "text": f"{task['state']} -> {r['to']} by {r['by']}: {r.get('note', '')}"})
            task["state"] = r["to"]
            task["state_at"] = r["at"]
            task["last_activity"] = r["at"]
            task.update(r.get("fields") or {})
        elif t == "status":
            task["history"].append({"at": r["at"], "kind": "status", "text": r["text"]})
            task["last_status"] = r["text"]
            task["last_status_at"] = r["at"]
            task["last_activity"] = r["at"]
        elif t == "set":
            task.update(r.get("fields") or {})
    return tasks


def get(tid: str) -> dict:
    task = task_state().get(tid)
    if task is None:
        raise KeyError(f"no task {tid}")
    return task


def by_linear(identifier: str) -> list[dict]:
    return [t for t in task_state().values() if t["linear"].upper() == identifier.upper()]


def in_state(*states: str) -> list[dict]:
    return sorted((t for t in task_state().values() if t["state"] in states), key=lambda t: t["at"])


# ---------- writes ----------


def can_move(frm: str, to: str) -> bool:
    if to == "cancelled":
        return frm not in TERMINAL
    return to in TRANSITIONS.get(frm, set())


def move(tid: str, to: str, by: str, note: str = "", **fields) -> dict:
    if to not in STATES:
        raise ValueError(f"unknown state {to!r}")
    task = get(tid)
    if not can_move(task["state"], to):
        allowed = sorted(TRANSITIONS.get(task["state"], set()) | ({"cancelled"} if task["state"] not in TERMINAL else set()))
        raise ValueError(f"{tid} is {task['state']}; it can move to {', '.join(allowed) or 'nothing'}, not {to}")
    fl._append(TASKS, [{"type": "move", "id": tid, "to": to, "by": by, "note": note, "fields": fields, "at": fl.now()}])
    return get(tid)


def add_status(tid: str, text: str) -> dict:
    if not text.strip():
        raise ValueError("status text is required")
    task = get(tid)
    if task["state"] in TERMINAL:
        raise ValueError(f"{tid} is {task['state']}")
    fl._append(TASKS, [{"type": "status", "id": tid, "text": text.strip(), "at": fl.now()}])
    if task["state"] == "stalled" and not task.get("pr"):
        move(tid, "running", "implementer", "status written after stall")
    return get(tid)


def set_fields(tid: str, **fields) -> None:
    get(tid)
    fl._append(TASKS, [{"type": "set", "id": tid, "fields": fields, "at": fl.now()}])


def slugify(text: str, limit: int = 40) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:limit].rstrip("-") or "task"


def guess_repo(labels: list[str]) -> str:
    repos = tasks_config().get("repos", {})
    for label in labels:
        name = label.lower().removeprefix("repo:")
        if name in repos:
            return name
    return tasks_config().get("default_repo", "example-repo")


def fetch_issue(identifier: str) -> dict:
    data = fl.linear_graphql(LINEAR_ISSUE, {"id": identifier})
    issue = data.get("issue")
    if not issue:
        raise KeyError(f"no Linear issue {identifier}")
    return issue


def new_record(issue: dict, repo: str | None = None, lane: str | None = None) -> dict:
    labels = [n["name"] for n in issue["labels"]["nodes"]]
    repo = repo or guess_repo(labels)
    repo_config(repo)
    if lane is None and repo != tasks_config().get("default_repo", "example-repo"):
        lane = "lane-tools"
    if lane is not None and lane not in LANES:
        raise ValueError(f"lane must be one of {', '.join(LANES)}")
    tid = fl.new_id("tk")
    project = issue.get("project") or {}
    return {
        "type": "task",
        "id": tid,
        "at": fl.now(),
        "linear": issue["identifier"],
        "title": issue["title"],
        "url": issue["url"],
        "project": project.get("slugId") or "",
        "project_name": project.get("name") or "",
        "repo": repo,
        "lane": lane,
        "state": "proposed",
        "branch": f"user/{issue['identifier'].lower()}-{slugify(issue['title'])}",
        "worktree": None,
        "pr": None,
        "plan": None,
        "last_activity": fl.now(),
    }


def create(issue: dict, repo: str | None = None, lane: str | None = None) -> dict:
    live = [t for t in by_linear(issue["identifier"]) if t["state"] != "cancelled"]
    if live:
        raise ValueError(f"{issue['identifier']} already has task {live[0]['id']} ({live[0]['state']})")
    rec = new_record(issue, repo, lane)
    fl._append(TASKS, [rec])
    return get(rec["id"])


# ---------- files ----------


def plan_path(tid: str) -> Path:
    return PLANS / f"{tid}.md"


def result_path(tid: str) -> Path:
    return PLANS / f"{tid}.result.md"


def worktree_path(tid: str) -> Path:
    return WORK / tid


def section(markdown: str, heading: str) -> str:
    """Text under '## heading' up to the next level-2 heading, or ''."""
    m = re.search(rf"^##\s+{re.escape(heading)}\s*$(.*?)(?=^##\s|\Z)", markdown, re.M | re.S | re.I)
    return m.group(1).strip() if m else ""


# ---------- fleet clones ----------
#
# The fleet keeps its own clones in ~/fleet/repos/<name>, outside ~/Documents, so the
# watcher under launchd can run git on them directly. The user's own clones are never used.


def repo_path(name: str) -> Path:
    return Path(os.path.expanduser(repo_config(name)["path"]))


def git(*args: str, cwd: Path | str | None = None, timeout: int = 600) -> str:
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args[:3])} failed: {(r.stderr or r.stdout).strip()[-500:]}")
    return r.stdout


def sync_repo(name: str) -> str:
    """Clone a missing repo (blobless) or fetch an existing one."""
    cfg = repo_config(name)
    if not cfg.get("remote"):
        return f"{name}: no remote configured, skipped"
    path = repo_path(name)
    if not (path / ".git").exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        git("clone", "--filter=blob:none", "--quiet", cfg["remote"], str(path), timeout=3600)
        return f"{name}: cloned to {path}"
    git("fetch", "--prune", "--quiet", "origin", cwd=path)
    return f"{name}: fetched"


def create_worktree(task: dict) -> Path:
    cfg = repo_config(task["repo"])
    if not cfg.get("remote"):
        raise RuntimeError(f"repo {task['repo']} has no remote in config.json tasks.repos")
    wt = worktree_path(task["id"])
    if wt.exists():
        return wt
    sync_repo(task["repo"])
    base = cfg.get("default_branch", "main")
    WORK.mkdir(parents=True, exist_ok=True)
    git("worktree", "add", "-b", task["branch"], str(wt), f"origin/{base}", cwd=repo_path(task["repo"]))
    return wt


def remove_worktree(task: dict, delete_branch: bool) -> None:
    path = repo_path(task["repo"])
    wt = task.get("worktree") or str(worktree_path(task["id"]))
    if Path(wt).exists():
        git("worktree", "remove", "--force", wt, cwd=path)
    else:
        git("worktree", "prune", cwd=path)
    if delete_branch:
        git("branch", "-D", task["branch"], cwd=path)


# ---------- implementer windows ----------


def agent_definition(lane: str) -> dict:
    """Read .claude/agents/<lane>.md into the --agents JSON shape.

    The implementer's cwd is its worktree, so Claude would not find agents in the
    fleet folder. Passing the definition with --agents keeps one source of truth.
    """
    text = (AGENTS_DIR / f"{lane}.md").read_text()
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
    if not m:
        raise ValueError(f"{lane}.md has no front matter")
    meta = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip()
    agent = {"description": meta.get("description", lane), "prompt": m.group(2).strip()}
    if meta.get("model"):
        agent["model"] = meta["model"]
    if meta.get("tools"):
        agent["tools"] = [t.strip() for t in meta["tools"].split(",") if t.strip()]
    return {lane: agent}


def implementer_command(task: dict) -> list[str]:
    cfg = fl.load_config()
    agents_file = fl.STATE / "agents" / f"{task['lane']}.json"
    agents_file.parent.mkdir(parents=True, exist_ok=True)
    agents_file.write_text(json.dumps(agent_definition(task["lane"])))
    return [
        "env",
        "FLEET_ROLE=implementer",
        f"FLEET_TASK={task['id']}",
        f"FLEET_WORKTREE={task['worktree']}",
        f"FLEET_BRANCH={task['branch']}",
        f"FLEET_ROOT={fl.ROOT}",
        cfg["claude_bin"],
        "--agents",
        json.dumps(agent_definition(task["lane"])),
        "--agent",
        task["lane"],
        "--settings",
        str(IMPLEMENTER_SETTINGS),
        "--add-dir",
        str(PLANS),
        "--name",
        window_label(task),
        "--permission-mode",
        cfg.get("tasks", {}).get("permission_mode", "auto"),
    ]


def window_label(task: dict) -> str:
    """The task's Rex window and session name: its lane without "lane-", then the task id."""
    return f"{task['lane'].removeprefix('lane-')}-{task['id']}"


def implementer_window(task: dict) -> str | None:
    return fl.rex_window(window_label(task)) or fl.rex_window(task["id"])


def first_message(task: dict) -> str:
    return (
        f"[dispatcher] Task {task['id']} ({task['linear']}: {task['title']}) is approved. "
        f"Implement the plan in {plan_path(task['id'])} in this worktree on branch {task['branch']}. "
        f"Write status with {TASKS_BIN} status {task['id']} \"...\" at the end of every turn. "
        f"When done: run the repo checks, commit, write {result_path(task['id'])}, then run {TASKS_BIN} ready {task['id']}."
    )


def send_to_window(wid: str, text: str) -> None:
    cfg = fl.load_config()
    fl.rex("send", "-s", cfg["rex_session"], "-w", wid, " ".join(text.split()))
    fl.rex("send-key", "-s", cfg["rex_session"], "-w", wid, "enter")


def launch_implementer(task: dict, message: str) -> str:
    """Open the task's Rex window (or reuse it) and type message into it."""
    cfg = fl.load_config()
    wid = implementer_window(task)
    if wid:
        send_to_window(wid, message)
        return "sent to the running implementer"
    fl.rex(
        "window", "new", "-s", cfg["rex_session"], window_label(task), "-c", task["worktree"], "--focus=false",
        "--", *implementer_command(task),
    )
    time.sleep(cfg.get("startup_wait_seconds", 20))
    wid = implementer_window(task)
    if not wid:
        raise RuntimeError("the implementer window did not stay open")
    send_to_window(wid, message)
    return "started the implementer"


def stop_implementer(task: dict) -> None:
    cfg = fl.load_config()
    wid = implementer_window(task)
    if not wid:
        return
    fl.rex("send-key", "-s", cfg["rex_session"], "-w", wid, "ctrl+c", check=False)
    fl.rex("send-key", "-s", cfg["rex_session"], "-w", wid, "ctrl+c", check=False)
    time.sleep(2)
    if implementer_window(task):
        fl.rex("window", "close", "-s", cfg["rex_session"], wid, check=False)


def start(tid: str, by: str = "dispatcher") -> dict:
    task = get(tid)
    if task["state"] != "approved":
        raise ValueError(f"{tid} is {task['state']}, not approved")
    running = len(in_state("running"))
    limit = tasks_config().get("max_running", 3)
    if running >= limit:
        raise ValueError(f"{running} task(s) already running (max_running {limit})")
    wt = create_worktree(task)
    task = {**task, "worktree": str(wt)}
    set_fields(tid, worktree=str(wt))
    launch_implementer(task, first_message(task))
    return move(tid, "running", by, f"worktree {wt}")


# ---------- board actions ----------


def approve(tid: str) -> dict:
    task = get(tid)
    if task["state"] != "proposed":
        raise ValueError(f"{tid} is {task['state']}, not proposed")
    if not plan_path(tid).exists():
        raise ValueError(f"no plan yet at {plan_path(tid)}")
    if not task.get("lane") or not task.get("repo"):
        raise ValueError(f"{tid} needs a repo and lane first (bin/tasks assign)")
    if not repo_config(task["repo"]).get("remote"):
        raise ValueError(f"repo {task['repo']} has no remote in config.json")
    return move(tid, "approved", "user", "plan approved", plan=str(plan_path(tid)))


def send_back(tid: str, note: str) -> dict:
    if not note.strip():
        raise ValueError("a note is required")
    task = get(tid)
    if task["state"] not in ("needs_review", "pr_open", "stalled"):
        raise ValueError(f"{tid} is {task['state']}; only needs_review, pr_open or stalled tasks can be sent back")
    if not task.get("worktree") or task.get("cleaned"):
        raise ValueError(f"{tid} has no worktree")
    task = move(tid, "running", "user", f"sent back: {note}")
    launch_implementer(task, f"[sent back by the user] {note} Fix it in this worktree, commit, update {result_path(tid)} and run {TASKS_BIN} ready {tid}.")
    return task


def cancel(tid: str, note: str = "") -> dict:
    task = move(tid, "cancelled", "user", note or "cancelled")
    stop_implementer(task)
    return task


# ---------- push gate ----------

DEFER_WORDS = re.compile(r"defer|follow-?up|future work|not (yet )?done|todo|left for later", re.I)
ISSUE_ID = re.compile(r"\b[A-Z]{2,6}-\d+\b")


def pr_body(task: dict) -> str:
    plan = plan_path(task["id"]).read_text()
    result = result_path(task["id"]).read_text()
    summary = section(result, "Summary")
    background = section(plan, "Background")
    if not summary or not background:
        raise ValueError("the result needs a '## Summary' section and the plan a '## Background' section")
    parts = [f"Fixes {task['linear']}", "", summary, "", "## Background", "", background]
    for title in ("Changes", "Testing"):
        body = section(result, title)
        if body:
            parts += ["", f"## {title}", "", body]
    return "\n".join(parts).strip() + "\n"


# The user, 2026-12-03: nothing internal to the fleet reaches a PR.
FLEET_INTERNALS = re.compile(
    r"\bout/(?:plans|cards|cards-held|briefs|patches|tmp|board|handoff|reviews|usage|slack|pr-bodies)\b"
    r"|\b(?:tk|ev|pr)_[0-9a-f]{6}\b"
    r"|\bbin/(?:tasks|fleet|events|promises|cards|slack-post|fleet-secret)\b"
    r"|/Users/[A-Za-z0-9._-]+/|~/fleet\b"
    r"|\bChloe\b"
    r"|\blane-(?:graph|sync|tools|platform|surfaces)\b"
    r"|\b(?:Apply patch|Tell the agent|board card|chief of staff|chief-of-staff)\b"
    r"|\bthe fleet\b|\bfleet (?:task|card|session|board|lane|plan)s?\b"
    r"|\b(?:memory/rules|docs/implementer|docs/card-check)\.md\b"
)


def fleet_internal_hits(text: str, where: str) -> list[str]:
    """One problem per line of text that names something internal to the fleet."""
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        m = FLEET_INTERNALS.search(line)
        if m:
            out.append(f"fleet internal {m.group(0)!r} in {where} line {n}: {line.strip()[:120]}")
    return out


def fleet_internal_problems(wt: str, base: str) -> list[str]:
    """Check every commit message and every added diff line between base and HEAD."""
    problems = fleet_internal_hits(git("log", "--format=%B", f"origin/{base}..HEAD", cwd=wt), "commit messages")
    current = "?"
    for line in git("diff", "--unified=0", f"origin/{base}...HEAD", cwd=wt).splitlines():
        if line.startswith("+++ "):
            current = line[6:] if line.startswith("+++ b/") else line[4:]
        elif line.startswith("+") and not line.startswith("+++"):
            problems += fleet_internal_hits(line[1:], current)
    return problems


def gate_problems(body: str) -> list[str]:
    """The user's PR gates: bare headings, and every deferral bullet names an issue."""
    problems = []
    for line in body.splitlines():
        if re.match(r"^#{1,6} ", line):
            if re.search(r"[():?]|—", line):
                problems.append(f"heading is not a bare noun phrase: {line}")
        elif DEFER_WORDS.search(line) and not ISSUE_ID.search(line):
            problems.append(f"deferral without an issue id: {line.strip()[:120]}")
    if "—" in body:
        problems.append("body contains an em dash")
    problems += fleet_internal_hits(body, "the PR body")
    return problems


def push(tid: str, dry_run: bool = False) -> dict:
    task = get(tid)
    if task["state"] != "needs_review":
        raise ValueError(f"{tid} is {task['state']}, not needs_review")
    if not result_path(tid).exists():
        raise ValueError(f"no result at {result_path(tid)}")
    repo = repo_config(task["repo"])
    base = repo.get("default_branch", "main")
    body = pr_body(task)
    problems = gate_problems(body)
    PR_BODIES.mkdir(parents=True, exist_ok=True)
    body_file = PR_BODIES / f"{tid}.md"
    body_file.write_text(body)
    if problems:
        raise ValueError("PR body fails the gates:\n" + "\n".join(problems))
    wt = task["worktree"]
    if dry_run:
        return {"would_run": ["pre-push checks in " + wt, f"git push -u origin {task['branch']}", gh_create_args(task, repo, base, body_file)], "body": body}
    stats = pre_push_check(task, base)
    git("push", "-u", "origin", task["branch"], cwd=wt, timeout=300)
    r = subprocess.run(gh_create_args(task, repo, base, body_file), capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError(f"gh pr create failed: {r.stderr.strip()[-400:]}")
    url = r.stdout.strip().splitlines()[-1]
    # The user, 2026-12-02: ask Greptile on the same click.
    try:
        c = subprocess.run(["gh", "pr", "comment", url, "--body", "@greptileai review"],
                           capture_output=True, text=True, timeout=60)
        greptile = "Greptile asked to review" if c.returncode == 0 else f"Greptile comment failed: {(c.stderr or c.stdout).strip()[-200:]}"
    except (OSError, subprocess.TimeoutExpired) as err:
        greptile = f"Greptile comment failed: {err}"
    return move(tid, "pr_open", "user", f"draft PR {url} ({greptile})", pr=url, pr_changed_at=fl.now(), diffstat=stats.strip()[-2000:])


def push_onto(tid: str, branch: str, lease: str, pr: str = "") -> dict:
    """Force-push a finished task onto the user's existing PR branch, only if that branch is still at lease."""
    task = get(tid)
    if task["state"] != "needs_review":
        raise ValueError(f"{tid} is {task['state']}, not needs_review")
    if not re.fullmatch(r"[0-9a-f]{7,40}", lease):
        raise ValueError("lease must be the commit sha the PR branch is at now")
    if not re.fullmatch(r"[A-Za-z0-9._/-]+", branch) or branch.startswith("-") or branch in ("main", "master"):
        raise ValueError(f"refusing to push onto {branch!r}")
    wt = task["worktree"]
    if not wt or not Path(wt).is_dir():
        raise RuntimeError(f"worktree {wt} is missing")
    if git("status", "--porcelain", cwd=wt).strip():
        raise RuntimeError("uncommitted changes in the worktree")
    git("fetch", "--quiet", "origin", branch, cwd=wt)
    if not git("log", "--oneline", f"origin/{branch}..HEAD", cwd=wt).strip():
        raise RuntimeError("no new commits on top of the PR branch")
    leaks = fleet_internal_problems(wt, branch)
    if leaks:
        raise RuntimeError("fleet internals in the commits or diff, fix them and rerun:\n" + "\n".join(leaks[:20]))
    stats = git("diff", "--stat", f"origin/{branch}...HEAD", cwd=wt)
    git("push", f"--force-with-lease={branch}:{lease}", "origin", f"HEAD:{branch}", cwd=wt, timeout=300)
    extra = {"pr": pr} if pr else {}
    return move(tid, "pr_open", "user", f"force-pushed onto {branch}", pr_changed_at=fl.now(), diffstat=stats.strip()[-2000:], **extra)


def pre_push_check(task: dict, base: str) -> str:
    """Refuse to push a dirty worktree, a wrong branch or an empty branch. Return the diff stat."""
    wt = task["worktree"]
    if not wt or not Path(wt).is_dir():
        raise RuntimeError(f"worktree {wt} is missing")
    if git("status", "--porcelain", cwd=wt).strip():
        raise RuntimeError("uncommitted changes in the worktree")
    if git("rev-parse", "--abbrev-ref", "HEAD", cwd=wt).strip() != task["branch"]:
        raise RuntimeError("the worktree is not on its task branch")
    git("fetch", "--quiet", "origin", base, cwd=wt)
    if not git("log", "--oneline", f"origin/{base}..HEAD", cwd=wt).strip():
        raise RuntimeError("no commits to push")
    leaks = fleet_internal_problems(wt, base)
    if leaks:
        raise RuntimeError("fleet internals in the commits or diff, fix them and rerun:\n" + "\n".join(leaks[:20]))
    return git("diff", "--stat", f"origin/{base}...HEAD", cwd=wt)


def gh_create_args(task: dict, repo: dict, base: str, body_file: Path) -> list[str]:
    return [
        "gh", "pr", "create", "--draft",
        "--repo", repo["gh"], "--base", base, "--head", task["branch"],
        "--title", f"{task['linear']}: {task['title']}",
        "--body-file", str(body_file),
    ]


# ---------- time ----------


def working_days_between(a: datetime, b: datetime) -> float:
    """Weekday time between a and b, in days (weekends do not count)."""
    total = 0.0
    cur = a
    while cur < b:
        nxt = min(b, (cur + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0))
        if cur.weekday() < 5:
            total += (nxt - cur).total_seconds() / 86400
        cur = nxt
    return total


def age(ts: str, now: datetime | None = None) -> timedelta:
    return (now or datetime.now(timezone.utc)) - fl.parse_ts(ts)


def role_check(tid: str) -> None:
    """An implementer may only act on its own task."""
    if os.environ.get("FLEET_ROLE") == "implementer" and os.environ.get("FLEET_TASK") != tid:
        raise PermissionError(f"this implementer owns {os.environ.get('FLEET_TASK')}, not {tid}")
