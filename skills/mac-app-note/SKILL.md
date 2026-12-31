---
name: mac-app-note
description: Relay one of the user's Mac board app notes (often with a screenshot). Polish notes go on the polish list card, bugs go straight to the app builder. Use when the user or the chat session passes a Mac app UI note, fix or polish idea.
---

# Mac app note

1. Read the user's full message and open every attached screenshot with the Read tool.
2. Decide what it is:
   - **Polish** (looks, layout, small behavior): it goes on the current polish list card (`mac-app-polish-list-2` since 2026-12-08; the fact in memory/facts.md names the current one). The chat session owns that card. If its `owner` is the chat session, send the chat session the note and the screenshot path, and leave the card alone. The builder gets the whole list only when the user picks "Start polish pass".
   - **Bug** (something broken that the user is hitting now, or they say "fix now"): it goes straight to the builder.
3. For a bug, send the running builder one message with what is wrong, what it should do, where it lives if known (file:line), the screenshot path, and a check that proves the fix. If no builder is running, start one with the rules in `docs/implementer.md`: local commits only, leave the user's uncommitted files alone, and don't reinstall the app while they are testing.
4. Append one dated line to `out/briefs/projects/mac-app-phases.md` under "The user notes": what is wrong, what it should do, and the screenshot path.
5. If the fix needs a locked file (board/server.py, lib, bin), the builder only scopes it and writes a patch file for an Apply patch card.
6. When the builder reports, put the result on the Mac app progress card (what changed, the commit, the checks, and the rebuild command). Tell the user in two lines. Write no new card for a single note.
