"""New review comments on the user's open PRs in the config github.org, filtered to the ones worth a wake.

One GraphQL query per poll reads every open PR's reviews and review threads. `events()` is pure:
it turns that payload into watcher items and decides which comments matter.
`REVIEWED_QUERY` and `reviewed_events()` do the same for open PRs by others that the user reviewed or
commented on (see `reviewed_events` for what fires there).

Fires once per comment (keyed by its database id) for:
  - a Greptile or Copilot inline finding marked P0 or P1 that the user has not replied to in its thread
  - an inline comment by a human other than the user that the user has not replied to in its thread
  - a review body by a human other than the user
Every other bot comment (P2 and lower, summaries, CI bots) gets no event.
Comments older than MAX_AGE are skipped, so the first run after a restart does not replay history.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

QUERY = """
query($q: String!) {
  search(query: $q, type: ISSUE, first: 25) {
    nodes {
      ... on PullRequest {
        url title
        reviews(last: 20) { nodes { databaseId url body createdAt author { __typename login } } }
        reviewThreads(last: 40) {
          nodes { comments(first: 15) { nodes { databaseId url body createdAt author { __typename login } } } }
        }
      }
    }
  }
}
"""

MAX_AGE = timedelta(hours=24)
FINDING_BOTS = {"greptile-apps", "copilot-pull-request-reviewer", "copilot"}
WAKE_SEVERITIES = {"0", "1"}
# Greptile puts a badge image first: <img alt="P1" src=".../badges/p1.svg">. A plain "P1:" or "[P1]" lead also counts.
SEVERITY = re.compile(r'alt="P(\d)"|^\W*P(\d)\b')


# Two searches in one request: inline review comments always come with a review, so reviewed-by
# finds them, and commenter finds PRs where the user only wrote in the conversation. One PR can be in both.
REVIEWED_QUERY = """
query($reviewed: String!, $commented: String!) {
  reviewed: search(query: $reviewed, type: ISSUE, first: 20) { ...prs }
  commented: search(query: $commented, type: ISSUE, first: 20) { ...prs }
}
fragment prs on SearchResultItemConnection {
  nodes {
    ... on PullRequest {
      url title number author { __typename login }
      commits(last: 1) { nodes { commit { oid committedDate } } }
      latestOpinionatedReviews(first: 10) { nodes { state submittedAt author { login } } }
      reviews(last: 30) { nodes { databaseId url body createdAt author { __typename login } } }
      comments(last: 20) { nodes { databaseId url body createdAt author { __typename login } } }
      reviewThreads(last: 40) {
        nodes { comments(first: 15) { nodes { databaseId url body createdAt author { __typename login } } } }
      }
    }
  }
}
"""


def search_query(login: str, org: str) -> str:
    return f"is:open is:pr archived:false org:{org} author:{login}"


def reviewed_search_vars(login: str, org: str) -> dict[str, str]:
    base = f"is:open is:pr archived:false org:{org} -author:{login} sort:updated-desc"
    return {"reviewed": f"{base} reviewed-by:{login}", "commented": f"{base} commenter:{login}"}


def reviewed_prs(data: dict) -> list[dict]:
    """The PRs from both searches in REVIEWED_QUERY's result, each once."""
    seen: dict[str, dict] = {}
    for search in (data["reviewed"], data["commented"]):
        for pr in search["nodes"]:
            if pr:
                seen.setdefault(pr["url"], pr)
    return list(seen.values())


def severity(body: str) -> str | None:
    m = SEVERITY.search(body)
    return (m.group(1) or m.group(2)) if m else None


def is_bot(author: dict | None) -> bool:
    if not author:
        return True  # a deleted account ("ghost") is nobody the user needs to answer
    login = author["login"].lower()
    return author.get("__typename") == "Bot" or login.endswith(("[bot]", "-bot"))


def excerpt(body: str, limit: int = 600) -> str:
    text = re.sub(r"<[^>]+>", "", body).strip()
    return text if len(text) <= limit else text[:limit] + "..."


def headline(body: str) -> str:
    return excerpt(body).splitlines()[0][:120] if body.strip() else ""


def at(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))  # Python 3.9 rejects "Z"


def fresh(c: dict, now: datetime) -> bool:
    return now - at(c["createdAt"]) <= MAX_AGE


def by(c: dict, login: str) -> bool:
    return bool(c.get("author")) and c["author"]["login"].lower() == login.lower()


def why_wake(c: dict, user: str) -> str | None:
    """The reason a comment should wake the chief, or None. Reply status is checked by the caller."""
    author = c.get("author")
    if author and author["login"].lower() == user.lower():
        return None
    if not is_bot(author):
        return f"comment from {author['login']}"
    if author["login"].lower() in FINDING_BOTS:
        sev = severity(c["body"])
        if sev in WAKE_SEVERITIES:
            return f"P{sev} finding from {author['login']}"
    return None


def item(pr: dict, c: dict, reason: str) -> dict:
    return {
        "source": "github",
        "kind": "review_comment",
        "title": f"{reason} on {pr['title']}: {headline(c['body'])}",
        "url": c["url"],
        "key": f"gh|comment|{c['databaseId']}",
        "detail": f"Comment id {c['databaseId']} (reply_to). PR {pr['url']}.\n\n{excerpt(c['body'])}",
    }


def events(prs: list[dict], user: str, now: datetime) -> list[dict]:
    out: list[dict] = []
    for pr in prs:
        if not pr:
            continue
        for thread in pr["reviewThreads"]["nodes"]:
            comments = thread["comments"]["nodes"]
            for i, c in enumerate(comments):
                reason = why_wake(c, user)
                if reason and fresh(c, now) and not any(by(r, user) for r in comments[i + 1 :]):
                    out.append(item(pr, c, reason))
        for review in pr["reviews"]["nodes"]:
            # Bot review bodies are summaries of the inline findings above, so only human bodies count.
            if review["body"].strip() and not is_bot(review.get("author")) and fresh(review, now):
                reason = why_wake(review, user)
                if reason:
                    out.append(item(pr, review, reason))
    return out


def reply_item(pr: dict, c: dict) -> dict:
    snippet = headline(c["body"])[:80]
    return {
        "source": "github",
        "kind": "review_comment",
        "title": f"Reply from {c['author']['login']} on PR #{pr['number']} the user reviewed: {snippet}",
        "url": c["url"],
        "key": f"gh|comment|{c['databaseId']}",
        "detail": f"Comment id {c['databaseId']} (reply_to). PR {pr['url']} ({pr['title']}).\n\n{excerpt(c['body'])}",
    }


def reviewed_events(prs: list[dict], user: str, now: datetime) -> list[dict]:
    """Events on open PRs by someone else that the user reviewed or commented on. Fires once per comment for:
      - a reply by a human other than the user in a review thread the user wrote in, after their last comment there
      - a review body or conversation comment by the PR author after the user's latest comment or review
    and once per head commit for a push after the user's standing "changes requested" review.
    """
    out: list[dict] = []
    for pr in prs:
        author = pr.get("author")
        if is_bot(author) or by(pr, user):
            continue
        threads = [t["comments"]["nodes"] for t in pr["reviewThreads"]["nodes"]]
        for comments in threads:
            mine = [i for i, c in enumerate(comments) if by(c, user)]
            if mine:
                for c in comments[mine[-1] + 1 :]:
                    if not is_bot(c.get("author")) and fresh(c, now):
                        out.append(reply_item(pr, c))

        conversation = pr["reviews"]["nodes"] + pr["comments"]["nodes"]
        user_times = [at(c["createdAt"]) for c in [*conversation, *(c for t in threads for c in t)] if by(c, user)]
        if user_times:
            last = max(user_times)
            for c in conversation:
                # Thread replies also create a review with an empty body; the loop above covers those.
                if by(c, author["login"]) and c["body"].strip() and at(c["createdAt"]) > last and fresh(c, now):
                    out.append(reply_item(pr, c))

        verdict = next((r for r in pr["latestOpinionatedReviews"]["nodes"] if by(r, user)), None)
        head = pr["commits"]["nodes"]
        if verdict and verdict["state"] == "CHANGES_REQUESTED" and head:
            commit = head[0]["commit"]
            pushed = at(commit["committedDate"])  # the committer date, close enough to the push for a wake
            if pushed > at(verdict["submittedAt"]) and now - pushed <= MAX_AGE:
                out.append({
                    "source": "github",
                    "kind": "reviewed_push",
                    "title": f"New push on PR #{pr['number']} the user requested changes on, by {author['login']}: {pr['title']}",
                    "url": pr["url"],
                    "key": f"gh|push|{pr['url']}|{commit['oid']}",
                    "detail": f"Head {commit['oid']} at {commit['committedDate']}, after the user's changes-requested review "
                              f"at {verdict['submittedAt']}.",
                })
    return out
