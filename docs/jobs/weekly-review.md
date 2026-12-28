# Weekly review (Fridays 3pm)

Goal: find the changes that would make next week's fleet cheaper, quieter or more accurate, and propose at most 3.

Evidence to look at: `bin/events stats --days 7` (what the user dismissed, event kinds that always close as `no_effect`, cards that waited longest, `board/reply` corrections), this week's lines in `memory/corrections.md`, and `bin/fleet cost` for each day. Each proposal must make the fleet more consistent, more accurate, cheaper or faster, or it does not go on the card. [D-048]

Write one card titled `Weekly review: week of <date>`. Each proposal says what to change, why, the evidence, and where the change lives. Choices are the proposals plus None of these.

When the user picks one, make it yourself if it lives in `memory/rules.md`, `watcher/`, `.claude/agents/` or `config.json`, and commit it (the user, 2026-12-09). Hooks, `bin/`, `lib/`, settings and `board/server.py` stay the user's by hand: put that change on an Apply patch card.
