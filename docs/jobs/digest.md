# Digests (8am, 12pm, 4pm weekdays)

Goal: The user opens the board and knows what to do first, and every card they open is current. Close each digest event as `fyi` and set `state/last_digest` with `date -u +%FT%TZ > state/last_digest`. Append to `out/digest/YYYY-MM-DD.md`, newest section on top.

At 8am, run `docs/card-check.md` first, so the list is built from current cards. The 12pm and 4pm digests skip the full check (the user, 2026-12-09). [D-094]

## 8am: The user's morning triage

Turn the open loops (open cards, promises due today, today's meetings, Linear issues in progress, unanswered Slack and email) into the digest and the Quest log. Same sections in the same order every day, quick to scan: [D-021]

1. **First:** at most 3 items, each with why it is first. Name a project here only when it changes today.
2. **Can wait:** what can slip past today without harm.
3. **Delegate:** what someone else should own, and who.
4. **Linear replies owed:** comments from the past week that mention or ask the user on open issues, not yet answered, no bot pings. Omit when empty. [D-005]
5. **Projects:** refresh `out/projects/registry.json` from Linear, then one line per project that moved, is stuck or has a deadline within 7 days (next step, waiting on whom). Skip quiet projects. [D-014]
6. **Standup draft:** The user's #team standup in the exact format of `memory/standup.md`, also as a card with a `slack` draft to the #team channel id in config `slack.bot_post_channels`.

Also at 8am:
- Read `out/handoff/<yesterday>.md` and `memory/project-state.md`.
- Every external meeting today has a brief and a prep card (see Meeting prep in your instructions).
- Run the "Recurring" items in each `accounts/<slug>/profile.md` that are due. [D-111]
- Write `out/board/attack.json`: up to 8 ranked items for today (card, title, why, when), fewer is fine, plus the standup card, one prep card per external meeting today and the usage digest card. Every item needs a card. If the write fails, report the exact error. [D-022, D-059]

## 12pm and 4pm

What changed since `state/last_digest`: new cards, what closed, promises due in the next 24 hours, anything overdue. Lead with what changes the Quest log. The 4pm digest ends with one cost line from `bin/fleet cost` (connector spend today plus this session).
