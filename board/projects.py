"""Project summaries for the board's GET /api/projects.

summarize() is a pure join of four sources: the project list (out/projects/registry.json),
the project field on cards, the task log and a cached copy of Linear status. Project names
differ between those sources, so the join key is the id at the end of each Linear project or
initiative URL (the "slug id", for example bd47aadec7d5). A card with only a project name
falls back to a case-insensitive name match. Anything still unmatched goes under Other.

The Linear cache is written by refresh_cache(), which the board runs on a timer. A request
only reads the cache file, so no request ever calls Linear and the app and the phone never
hold a Linear key.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

OPEN = ("open", "failed", "sending", "snoozed")
_SLUG = re.compile(r"linear\.app/[^/]+/(?:project|initiative)/(?:[^/?#]*-)?([0-9a-f]{12})(?:[/?#]|$)")

# Project status, health, target, milestones with progress, and issues In Progress.
# first: 25 keeps the query under Linear's complexity limit of 10,000 (50 and 50 scored 14,975).
QUERY = """
query Projects($ids: [String!]) {
  projects(filter: { slugId: { in: $ids } }, first: 25) {
    nodes {
      slugId name url health targetDate updatedAt
      status { name }
      projectMilestones { nodes { name targetDate progress sortOrder } }
      issues(filter: { state: { type: { eq: "started" } } }, first: 25) {
        nodes { identifier title url updatedAt assignee { name } state { name } }
      }
    }
  }
}
"""


def slug_id(url: str | None) -> str | None:
    """The slug id at the end of a Linear project or initiative URL, or None."""
    m = _SLUG.search(url or "")
    return m.group(1) if m else None


def _parse(at: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat((at or "").replace("Z", "+00:00"))
    except ValueError:
        return None


def current_milestone(milestones: list[dict]) -> dict | None:
    """The first milestone not yet finished, in Linear's own order."""
    for m in sorted(milestones, key=lambda m: (m.get("sortOrder") is None, m.get("sortOrder") or 0)):
        if (m.get("progress") or 0) < 1:
            return {"name": m.get("name"), "target": m.get("targetDate"), "progress": m.get("progress") or 0}
    return None


def summarize(registry: dict, cards: list[dict], tasks: list[dict], waiting: list[dict], cache: dict, now: datetime) -> dict:
    """One summary per project, plus Other for what matched none, plus the Linear data's age."""
    projects: dict[str, dict] = {}
    by_name: dict[str, str] = {}

    def entry(key: str, name: str, url: str | None, listed: bool, kind: str = "project", extra: dict | None = None) -> dict:
        p = projects.get(key)
        if p is None:
            p = projects[key] = {"key": key, "name": name, "url": url, "kind": kind, "in_registry": listed,
                                 "target": None, "linear": None, "cards": [], "tasks": [], "waiting": [], "last_change": None}
            by_name.setdefault(name.strip().lower(), key)
        if extra:
            p.update({k: v for k, v in extra.items() if v is not None})
        return p

    for kind, items in (("initiative", registry.get("initiatives") or []), ("project", registry.get("projects") or [])):
        for item in items:
            key = slug_id(item.get("url")) or f"name:{item.get('name', '').strip().lower()}"
            entry(key, item.get("name") or key, item.get("url"), True, kind,
                  {"id": item.get("id"), "target": item.get("target"), "team": item.get("team"), "brief": item.get("brief")})

    linear = {p.get("slugId"): p for p in (cache.get("projects") or []) if p.get("slugId")}
    for key, p in projects.items():
        lp = linear.get(key)
        if lp:
            by_name.setdefault((lp.get("name") or "").strip().lower(), key)

    other = {"cards": [], "tasks": [], "waiting": []}

    def find(name: str | None, url: str | None, label: str) -> dict | None:
        key = slug_id(url)
        if key:
            return projects.get(key) or entry(key, name or label, url, False,
                                              "initiative" if "/initiative/" in (url or "") else "project")
        if name:
            key = by_name.get(name.strip().lower())
            if key:
                return projects[key]
        return None

    card_project: dict[str, dict] = {}
    for c in cards:
        if c.get("status") not in OPEN:
            continue
        proj = c.get("project") or {}
        p = find(proj.get("name"), proj.get("url"), c.get("id", ""))
        row = {"id": c.get("id"), "title": c.get("title"), "status": c.get("status"), "updated": c.get("updated") or c.get("created")}
        (p["cards"] if p else other["cards"]).append(row)
        if p:
            card_project[c.get("id")] = p

    for t in tasks:
        if t.get("state") in ("done", "cancelled", "merged"):
            continue
        row = {"id": t.get("id"), "linear": t.get("linear"), "title": t.get("title"), "state": t.get("state"),
               "updated": t.get("last_activity") or t.get("state_at")}
        slug = t.get("project") or None
        p = projects.get(slug) if slug else None
        if p is None and slug:
            p = entry(slug, t.get("project_name") or slug, None, False)
        if p is None and t.get("project_name"):
            p = find(t.get("project_name"), None, "")
        (p["tasks"] if p else other["tasks"]).append(row)

    for w in waiting:
        p = card_project.get(w.get("card"))
        row = {"person": w.get("person"), "what": w.get("what"), "card": w.get("card"), "since": w.get("since")}
        (p["waiting"] if p else other["waiting"]).append(row)

    for key, p in projects.items():
        lp = linear.get(key)
        if lp:
            issues = (lp.get("issues") or {}).get("nodes") or []
            p["linear"] = {
                "name": lp.get("name"),
                "status": (lp.get("status") or {}).get("name"),
                "health": lp.get("health"),
                "target": lp.get("targetDate"),
                "milestone": current_milestone((lp.get("projectMilestones") or {}).get("nodes") or []),
                "in_progress": [{"id": i.get("identifier"), "title": i.get("title"), "url": i.get("url"),
                                 "assignee": (i.get("assignee") or {}).get("name"), "state": (i.get("state") or {}).get("name")}
                                for i in issues],
                "updated": lp.get("updatedAt"),
            }
            p["target"] = p["target"] or lp.get("targetDate")
        times = [r.get("updated") for r in p["cards"] + p["tasks"]] + [(p["linear"] or {}).get("updated")]
        times = [t for t in times if _parse(t)]
        p["last_change"] = max(times, key=lambda t: _parse(t)) if times else None

    fetched = _parse(cache.get("fetched_at"))
    return {
        "projects": sorted(projects.values(), key=lambda p: (not p["in_registry"], p["kind"] != "project", p["name"].lower())),
        "other": other,
        "linear": {
            "fetched_at": cache.get("fetched_at"),
            "age_seconds": int((now - fetched).total_seconds()) if fetched else None,
            "error": cache.get("error"),
            "error_at": cache.get("error_at"),
        },
    }


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def write_atomic(path: Path, obj) -> None:
    """Writes in one step: a reader sees the old file or the new one, never half of one."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(obj, indent=1))
    os.replace(tmp, path)


def refresh_cache(registry: dict, cache_path: Path, read, now: datetime) -> dict:
    """Reads Linear once for every project in the list and writes the cache. A failed read
    keeps the last good copy and records the error beside it."""
    ids = sorted({s for s in (slug_id(p.get("url")) for p in registry.get("projects") or []) if s})
    old = read_json(cache_path, {})
    stamp = now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        data = read(QUERY, {"ids": ids})
        cache = {"fetched_at": stamp, "projects": data["projects"]["nodes"], "error": None, "error_at": None}
    except Exception as err:  # any failed read keeps the last good copy
        cache = {**old, "error": str(err)[:300], "error_at": stamp}
        cache.setdefault("fetched_at", None)
        cache.setdefault("projects", [])
    write_atomic(cache_path, cache)
    return cache
