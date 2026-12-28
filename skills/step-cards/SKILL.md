---
name: step-cards
description: Turn a manual how-to that the user must run (terminal commands, a setup, a test run) into one board card per step, each with a single copyable command. Use when a task needs the user's own access or hands and has 2 or more steps.
---

# Step cards for a manual how-to

1. Test every command you can first (a fake server, a dry run, `--help`). Say on the card what was tested and what was not.
2. Write one card per step, ids `<slug>-step-1` to `<slug>-step-N`. Title: `<Task> <n> of <N>: <what this step does>`.
3. Each card: `found` says what the step does and what the user should see when it works. `draft` is `{"kind": "text", "body": "<one command>"}`. `choices` null. `effort` quick. Same `project` on every card.
4. Use absolute paths and `cd <dir> && ...`, so each command runs from any terminal. Say when a step must stay running in its own tab.
5. The last step tells the user to reply on it when done, and names what you do with the result.
6. Rewrite the parent card to point at step 1 and drop its choices. Add step 1 to the Quest log only when it is due today.
7. When the user replies on any step, update that step card first, then go on.
8. Delete all step cards in the same turn once the run is done.

Used for: Slack Socket Mode setup (Dec 2), a customer alert test (Dec 3), a scheduled job's first run (Dec 3).
