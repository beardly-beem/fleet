# Card check

Why: The user often opened a card and found it a little outdated (2026-12-02). Goal: every open card matches its source before he opens it. Run it at the 8am digest and the 5:30pm sweep on weekdays, in the events session only (the user, 2026-12-09: no longer at 12pm and 4pm). Between checks, an event that touches an open card updates that card before the event closes. [D-094, D-095]

Scope: every open card, and every snoozed card that comes back before the next check, Quest log and project progress cards first. Read only what changed since the card file was last written: the Linear issue, the PR (state, reviews, checks, conflicts, and whether a draft comment is already posted), the Slack or email thread with the user's own replies, `bin/tasks show`, `bin/promises list`, the live invite, and whether the card's links, branches, commits and patch hash still resolve.

Done when each card is one of:
- **Current**, and left alone. Do not reword a current card.
- **Updated in place**: stale title, recommendation, choices, relative dates and overtaken drafts rewritten, no old version left below, `thread`, `project` and `task` kept, and the Quest log entry and `waiting` context fixed to match. Never overwrite a draft the user edited: say what changed in the Tell the agent panel instead. Re-hash only a patch you rewrote and re-tested.
- **Closed** by the delete rule in `memory/rules.md` when it went moot, or a "Looks done, close?" card on indirect evidence.
- **Skipped**, with the reason: the user's note on it is still open (answer that first), the other session owns it, or its source failed (say so on the card).

Report in one digest line: how many checked, which updated and why, which could not be checked. No chat message and no new card. Never call a card checked when its source was not read. This is read-only: nothing is sent and nothing in Linear or GitHub changes.
