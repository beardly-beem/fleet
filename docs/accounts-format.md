# Accounts

One folder per customer account: `accounts/<slug>/` (the user, 2026-12-03). Local only, never pushed anywhere. Two files:

## profile.md: who and how
Durable pointers: the account's org id in your systems, people and roles, channels, sources of truth and schema locations, account rules, and recurring duties. No counts or live numbers (re-query them). No rows, emails or exports.

Every line uses the fleet fact format (taken from factoid):
`- <one plain sentence> (source: <link>, <YYYY-MM-DD>; expires: never | until changed | <YYYY-MM-DD>)`
- The sentence stands alone: names, not pronouns.
- `source` is a link to where it came from (Slack, email thread, Linear, card, archived Notion row, brief).
- When a fact changes, replace the line in place and cite the new source. The nightly pass drops lines past their expiry date.

The 8am session runs each profile's "Recurring" items when due.

## notes.md: what we did and decided
A running log of our own work on the account, newest first. It records what no source holds: what the fleet built, drafted or sent, what the user decided, and what is owed each way. No call entries (the user, 2026-12-03): the CRM connector is the source for calls, so look them up there.

Format, one entry per line under a `## YYYY-MM-DD` heading (Mountain time):
`- <kind>: <one or two plain sentences>. <link>`
Kinds (no `call` kind):
- `work`: done or in progress (card, PR, task, script run, report).
- `decision`: the user's call, with where they made it.
- `sent`: what went out and to whom, after it went.
- `waiting`: what someone owes us, and since when.

Write an entry when something changes, not on a schedule: a card closes or is rewritten, the user decides, a PR or task moves, something is sent, a lane finishes. Never add an entry for nothing (no "checked, no change").

Read before prep, triage, drafts or engineering work on the account, put it in every subagent brief for that account, and read it before answering the user about the account. Check anything live (status, numbers, dates) against its source before relying on it.

The nightly pass folds entries older than 60 days into a dated `## Earlier` summary of a few lines (decisions and open threads kept).

Create both files the first time an account gets a fact or a note. A new account's slug is its plain name in lowercase with hyphens (for example `keywords-studios`).
