---
name: pr-inline-notes
description: Turn review notes (file:line plus text) into board github drafts that post as inline PR comments. Use when the user asks to post review comments in line on a GitHub PR.
---

# PR review notes as inline comments

## Steps

1. Get the notes, each as `path:line` plus body (usually the reviewer's `out/reviews/<repo>-<n>.md` or a card's text draft).
2. Get the PR head: `gh pr view <n> -R <repo> --json headRefOid`. If it moved since the review, check each line still holds the same code at the new head (`gh api repos/<repo>/contents/<path>?ref=<sha>`). Re-anchor or flag any that moved.
3. Find which lines are commentable: list the hunks with `gh api repos/<repo>/pulls/<n>/files` and read the new-side ranges from each `@@ -a,b +c,d @@` header. A line is commentable only inside `c .. c+d-1`.
4. Build one card with `drafts` (never one card per comment):
   - Inside the diff: `{"kind": "github", "repo", "pr", "path": "<full repo path>", "line": N, "commit_id": "<head sha>", "label": "<file>:N", "body": "..."}`.
   - Outside the diff: drop path and line, start the body with the file and line in backticks, and label it "posts on the PR conversation".
   - Replies to existing threads use `reply_to` instead, and the board resolves the thread after posting.
5. No choices on this card. Recommendation: Send all, then submit the review on GitHub if the user wants it shown as a review.

## Pitfalls

- Use the full repo path (for example `thread-analysis/skill/scripts/classify_runs.py`), not the short name from the notes.
- Never put a push or patch choice on the same card. Send all completes the card.
