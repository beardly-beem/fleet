# Fleet

An always-on chief of staff in Claude Code, running in [Rex](https://www.superlogical.com/rex), fed by a plain watcher script.

This repo is the template: code, agents, skills and config examples. It holds no memory content, accounts, cards, state or customer data. Those stay on the Mac, and move between Macs only in the encrypted backup (`scripts/backup.sh`).

## First-time installation

```bash
cd ~ && git clone https://github.com/beardly-beem/fleet.git fleet && cd ~/fleet && ./bootstrap.sh --dry-run
```

```bash
cd ~/fleet && ./bootstrap.sh
```

`bootstrap.sh` installs the tools, builds the venvs, renders the launchd jobs, clones the Mac app and the work repos, installs skills and the leak gate, then prints the manual steps. To move memory, accounts and state over from another Mac, run `scripts/backup.sh` there and `./bootstrap.sh --restore <archive>` here.

On the first run `bootstrap.sh` asks a few onboarding questions: your name, work email, time zone (default from the Mac), the agent's name (default Chloe), your GitHub username, your Slack user id and the DM channel id for the agent's posts, your CRM connector's display name and tool prefix, and a video meeting link. Only name, email, time zone, agent name and the CRM answers are required. The answers go to `~/.config/fleet/onboarding.json` (mode 600) and from there into the onboarding blocks of `memory/facts.md` and `memory/persona.md`, and into `config.json` (`calendar.calendar_id`, `publish.prefix`) and `config.guard.json` (`mail`, `slack.user_id`, the DM in `slack.bot_post_channels`, `crm_connector`). Run `./bootstrap.sh --onboard` to change an answer. For a run with no prompts, pass `--answers <file>` (a JSON object with the keys in `bootstrap.sh`) or set `FLEET_ONBOARD_<KEY>`, for example `FLEET_ONBOARD_EMAIL=you@example.com`. After onboarding, `memory/facts.md` holds your email and ids, so the leak gate refuses a commit of it. Keep it local. The code and the Mac app still call the agent Chloe.

The `accounts` and `prep` agents read calls, accounts and people from a CRM connector. Onboarding sets `crm_connector` in `config.guard.json` (display name and tool prefix). Add the connector's write tools to `crm_connector.blocked_tools` so the guard blocks them. The agents list its tools as `mcp__claude_ai_CRM__*`, and the bootstrap checklist prints the one command that points them at another prefix.

## Leak gate

Every commit runs `scripts/leak-check --staged` (gitleaks plus a customer-name denylist at `~/.config/fleet/denylist.txt`, which is never committed; `denylist.example.txt` shows the format). CI runs gitleaks and a pattern scan on every push. Run `scripts/leak-check` before any push to scan the whole tree and history.

## How it fits together

| Piece | What it does | Where |
|---|---|---|
| Watcher | Polls GitHub, Linear and the promise log every 5 minutes at no token cost, Slack every 15 minutes and Google Calendar every 30 minutes through the connectors (see below). Records new items as events and types a wake-up into the chief's pane. Restarts the chief if its pane is gone. | `watcher/watch.py`, `launchd/local.fleet.watch.plist.tmpl` |
| Digests | Wake the chief at 8am, 12pm and 4pm on weekdays. The 8am run restarts it in a fresh session first. | `launchd/local.fleet.digest*.plist.tmpl` |
| Chief of staff | One long-running Claude Code session (Opus) in Rex session `fleet`, window `chief`, with Remote Control on so you can steer it from your phone. | `.claude/agents/chief-of-staff.md` |
| Subagents | `accounts`, `eng`, `prep`, `reviewer` and the five lanes. The chief calls them per event. They are not always-on. | `.claude/agents/` |
| Event log | Append-only. Every event must be closed with a disposition. The Stop hook blocks the chief from ending a turn while delivered events are open. | `state/events.jsonl`, `bin/events`, `hooks/stop_gate.py` |
| Promises | Things promised by a time. The watcher raises an event when one is due within 2 hours or overdue. | `state/promises.jsonl`, `bin/promises` |
| Policy | Blocks sends, outward writes, pushes and drafts with secrets or commitments. | `hooks/guard.py`, `.claude/settings.json` |
| Memory | Corrections log and standing rules. `memory/rules.md` loads every session through `CLAUDE.md`. | `memory/` |
| Output | Cards that need you, briefs and daily digests. | `out/cards/`, `out/briefs/`, `out/digest/` |

Dispositions: `card`, `brief`, `promise`, `delegated`, `fyi`, `social`, `no_effect`. Closing as `card` fails unless `out/cards/<id>.md` exists.

## What this fleet owns

This fleet owns your triage and meeting prep:

- **Morning triage:** the 8am digest is a ranked attack list (first, can wait, delegate) plus a #team standup draft.
- **Meeting prep:** `prep` writes a 7-section brief for every meeting with outside attendees.

## Board

Open http://127.0.0.1:4317. The board runs from `board/server.py` under launchd (`local.fleet.board`) and lists every card the chief writes to `out/cards/<id>.json`.

- **Needs you / Snoozed / Closed today.** The tab title shows how many cards need you.
- **Each card:** background, what the chief found, its recommendation, and usually a draft.
- **Send** (click twice to confirm) sends exactly the draft shown, through the Slack or Gmail connector. Your click is the approval. The chief itself can never send. The board records the link and whether the sent text matched the draft.
- **Edit** the draft (and the To, Cc and Subject for email) before sending, **Done**, **Dismiss**, **Snooze** (1 hour, 3 hours, tomorrow 8am, Monday 8am or a time you pick), and **Tell the chief**, which reaches the chief as a `board/reply` event.
- **Ownership:** the chief owns card content. The board owns status, your edits and the activity log in `state/board.json`. The chief can't edit that file.
- **Safety:** the server listens on 127.0.0.1 only. Every action needs a token that changes on each restart and is only in the page, and requests must come to the board's own address, so another website can't trigger a send.
- **Cost:** a Send is one short Haiku call, about $0.01 against your subscription.

## Scheduled jobs

| Job | When | What |
|---|---|---|
| `local.fleet.watch` | every 5 minutes | polls every source, wakes the chief, writes the heartbeat, fetches the repo clones every 30 minutes |
| `local.fleet.digest-morning` | weekdays 8am | fresh chief session (waits up to 15 minutes if the chief is working) and the morning attack list |
| `local.fleet.digest` | weekdays 12pm and 4pm | digests; the 4pm one ends with a cost line |
| `local.fleet.sweep` | weekdays 5:30pm | commitment sweep (your Slack and sent mail into the promise log) |
| `local.fleet.weekly` | Fridays 3pm | the chief reviews its own week and proposes up to 3 changes |
| `local.fleet.board` | always | the board at http://127.0.0.1:4317 |

Digests, the sweep and the weekly review skip while you are out of office.

## Repos

Clones of the repos in `config.json` `tasks.repos` live in `repos/<name>` (each entry's `gh` field is its GitHub name). The watcher fetches them every 30 minutes (`tasks.sync_minutes`) and fast-forwards a clean default branch. The chief and `eng` read them; only task implementers change code, in their own worktrees.

## Health

- The board shows a red banner when the watcher has not run for 15 minutes.
- `bin/fleet cost [YYYY-MM-DD]` shows connector spend for a day, plus the chief's current session.
- `bin/fleet fresh` refuses while the chief is mid-turn or has subagents running (`--force` overrides). The 8am restart waits up to 15 minutes, then skips the restart rather than cut work off.

## Out of office and failures

- **Out of office:** the watcher counts you as out when a calendar block covers the current time and is either Google's out-of-office type or has a title like OOO, out of office, PTO, vacation, holiday, "(observed)" or a US holiday name (Thanksgiving, Christmas and so on). A block of 6 hours or more makes the whole day a day off. While you are out it sends no wake-ups and skips digests, the 5:30pm sweep and the Friday review. It keeps recording events and delivers them in one wake-up when you are back. A skipped weekly review is not made up.
- **Failing sources:** if a source fails 3 runs in a row, the watcher raises one `watcher/source_failing` event per source per day, and the chief turns it into a card.

## Setup

`bootstrap.sh` covers these on a first-time installation. By hand:

1. **Linear key for the watcher.** The watcher runs outside Claude, so it can't use the Linear connector. Store a Linear personal API key in the login keychain once:

   ```bash
   security add-generic-password -a "$USER" -s fleet-linear -w
   ```

   It prompts for the key. Leave it out to run without Linear. The watcher logs a skip and carries on.

2. **Check what the watcher sees**, without changing anything:

   ```bash
   python3 watcher/watch.py --dry-run
   ```

3. **Record today's backlog as already handled**, so the first real run doesn't flood the chief:

   ```bash
   python3 watcher/watch.py --seed
   ```

4. **Start the chief once by hand**, so you can answer the folder trust and Remote Control prompts:

   ```bash
   bin/fleet up
   ```

   Open Rex, go to session `fleet`, tab `chief`, and accept any prompts.

5. **Load the launchd jobs**:

   ```bash
   bin/install-launchd
   ```

6. **Confirm it runs**:

   ```bash
   bin/fleet status
   ```

   ```bash
   bin/fleet logs
   ```

## Known risks

- **macOS privacy.** Keep this folder out of `~/Documents`, `~/Desktop` and `~/Downloads`. macOS blocks launchd's Python from reading those, and the watcher fails with "Operation not permitted". The launchd jobs are templates (`launchd/*.plist.tmpl`) that `bin/install-launchd` renders for this folder, so after a move just rerun it.
- **Sleep.** launchd jobs don't run while the Mac sleeps. Missed digests run on wake, and the watcher picks up on its next run. For true always-on, keep the Mac awake on power.
- **Typing into the pane.** The watcher types its wake-up into the chief's pane. If you are typing in that pane at the same moment, the two mix. Steer the chief through Remote Control, or wait for a wake-up to finish.
- **Gmail connector is the wrong account.** It is signed in to a personal account. The fleet blocks it and uses Superhuman (your work mailbox, config `mail.account`) for reading and sending email.
- **Permission mode.** The chief runs in `auto` mode so it doesn't stall on prompts. The hooks and deny rules still apply in every mode.

## Engineering tasks

A Linear issue can become a task that a Claude agent implements in its own git worktree. You approve twice: the plan before any code, and the push before any PR. The full design is in `docs/spec-eng-and-projects.md`.

- **Ledger:** `state/tasks.jsonl`, append-only, through `bin/tasks`. States: proposed, approved, running, needs_review, pr_open, merged, done, plus cancelled and stalled. `bin/tasks` refuses any move outside the spec's state machine.
- **Trigger:** add the `fleet:build` label to a Linear issue assigned to or created by you. The watcher makes a proposed task and an `eng/build_request` event. You can also run `bin/tasks new ENG-1234`.
- **Plan:** the chief picks the lane and has it write `out/plans/<task>.md`. A card with Approve plan appears.
- **Start:** the watcher starts approved tasks, at most 3 at once (`tasks.max_running`). Each gets a worktree at `work/<task>` on branch `fleet/<issue>-<slug>` and its own Rex window in session `fleet`, named after the task.
- **Lanes:** `lane-graph`, `lane-sync`, `lane-platform`, `lane-surfaces` (paths in the main repo, `tasks.default_repo`, as `tasks.lanes` lists them) and `lane-tools` (every other repo in `tasks.repos`), all on Opus. Their shared rules are in `docs/implementer.md`. The `reviewer` agent reviews PRs on `review_request` events and writes `out/reviews/`.
- **Hooks:** implementers edit only their worktree and their plan and result files, commit only on their branch, and cannot push, write to GitHub or use connector writes (`hooks/guard.py`). They cannot end a turn without a status line (`hooks/stop_gate.py`). Their hooks load from `hooks/implementer-settings.json`.
- **Checks:** the watcher follows each PR with `gh` (CI failures, requested changes, merge), marks a task done once the Linear issue is completed, marks it stalled after 2 hours with no status (running) or 2 working days with no PR change, and removes worktrees 3 days after done or cancelled.
- **Repos:** the fleet keeps its own clones in `repos/<name>`, outside `~/Documents`, so the watcher can run git under launchd. `bin/tasks repos-sync` clones missing ones (blobless) and fetches the rest. The list is `tasks.repos` in `config.json`.

Board actions, for the board to call (your click is the approval):

```bash
bin/tasks approve <task>
```

```bash
bin/tasks push <task>
```

```bash
bin/tasks send-back <task> "<note>"
```

```bash
bin/tasks cancel <task>
```

`push` refuses unless the task is `needs_review`, the worktree is clean and on its branch, and the PR body passes your PR gates. It pushes the branch, opens a draft PR with `gh pr create --draft --body-file` (body built from the plan and result) and moves the task to `pr_open`. `push --dry-run` shows the body and commands without running them.

## Everyday commands

```bash
bin/events open
```

```bash
bin/promises list
```

```bash
bin/fleet wake "Draft a reply to the Acme thread"
```

```bash
bin/fleet fresh
```

## Slack

Connectors only exist inside Claude, so `watcher/connector.py` runs one short headless Haiku session per tool call, in parallel, and the watcher parses the raw results itself. The model never rewrites what the connector returned. `watcher/slack_source.py` uses it for Slack.

- **What it watches:** DMs, group DMs, @mentions of you, and every channel starting with `cust-` or `deal-` plus the channels in `slack.channels`. The channel list refreshes once a day, so new `cust-` and `deal-` channels are picked up on their own.
- **Events:** one per DM or mention, and one per channel per poll that summarizes the new messages. Your own messages and the GitHub app are skipped (`ignore_user_ids`).
- **Cost:** about $0.05 per poll and $0.02 a day for the channel list. At every 15 minutes from 7am to 7pm on weekdays, that is roughly $2.30 a day. Change `slack.interval_minutes` in `config.json` to trade speed for cost.
- **No silent gaps:** if any search fails, the watcher keeps its old checkpoint and retries next run. Each search returns at most 20 results, so a very busy window can still be cut short.
- **Outside wake hours** Slack is not polled. The first poll of the morning covers the night, up to 20 results per search.

## Calendar

`watcher/calendar_source.py` lists the next 7 days of your work calendar (`calendar.calendar_id`) through the Google Calendar connector every 30 minutes in wake hours, and compares it with the last poll's snapshot in `state/calendar.json`.

- **invite:** an invite you haven't answered.
- **change:** a meeting moved, or its attendees changed.
- **cancel:** a meeting disappeared before it started.
- **prep:** a meeting with attendees outside your company domains (`calendar.internal_domains`) starts within 14 hours (`prep_lead_hours`). The last poll of the day (before 7pm) covers meetings until 9am the next morning.
- **Cost:** about $0.013 per poll, roughly $0.32 a day.
- **First run** records what exists as already handled.

## Email (Superhuman)

`watcher/mail_source.py` searches your mail through the Superhuman connector every 15 minutes in wake hours:

- **email:** unread inbox mail from a person outside your company domains (`mail.internal_domains`). Superhuman's "Other" split and automated senders (no-reply, notifications and so on) are skipped.
- **email_reply:** a new message from anyone on a thread you have sent to.
- **Cost:** two searches, about $0.02 per poll, roughly $1 a day.
- **First run** starts from now.

The board sends email through Superhuman too: it creates a draft with the exact card text, checks the words match, then sends it with Superhuman's 1-minute undo window. The chief can only read mail.

## Adding another connector source

Add a `poll_<name>()` function to `watcher/watch.py` that returns items with `source`, `kind`, `title`, `url` and a stable `key`. Register it in `SOURCES` and add its name to `sources` in `config.json`. The `key` is how the watcher avoids repeats, so include whatever should count as "new" (for example the message timestamp).
