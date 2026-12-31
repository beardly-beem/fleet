# Spec: engineering work and project tracking in the Claude fleet

Status: approved for phase 1, all open questions decided, 2026-11-23

## Why

The user wants to move off Grok Bot for two reasons:

1. **Model quality.** The Grok eng pod plans and codes with weaker models.
2. **Projects get lost in chats.** In Grok, state lives in each bot's chat. To learn where a project stands, the user has to remember which bot owns it and scroll back.

So the rule for this design: **no state lives in a conversation.** Every task and project lives in Linear plus an append-only file in `~/fleet/state/`, and every view (board, digest) is built from those. Any session can die, restart or compact, and nothing is lost.

## What exists today

- The watcher records new Linear assignments and notifications as events.
- The chief can call the `eng` subagent, which only reads.
- When an event is closed, nobody follows the issue, the PR or the work.

## Goals

1. A Linear issue can become a task that a Claude agent implements in its own git worktree.
2. The user approves twice: the plan before any code, and the push before any PR.
3. Every task has one record with its state, branch, PR and Linear link, visible on the board.
4. "Done" is checked against GitHub and Linear, not assumed.
5. Stalled tasks are noticed without the user asking.
6. Projects (Linear GTM initiatives and projects) have one status page each, kept current from the task records.
7. Every Grok Bot job is moved over or retired on purpose, by name.

## Non-goals

- Agents merging PRs, posting review comments or changing Linear state on their own. These stay behind the user's click.
- Customer-facing sends from implementers. Only the chief prepares sends, and only the board sends them.

## Design

### 1. Task record

New append-only log `state/tasks.jsonl` and CLI `bin/tasks`, built the same way as `bin/events`.

| Field | Meaning |
|---|---|
| `id` | `tk_xxxxxx` |
| `linear` | issue identifier, such as `ENG-1234` |
| `project` | Linear project or initiative slug, from the issue |
| `repo` | a `tasks.repos` name, such as `example-repo` |
| `lane` | which implementer agent (see section 3) |
| `state` | see the state machine below |
| `branch`, `worktree`, `pr` | filled in as the task runs |
| `plan` | path to the approved plan |
| `last_activity` | updated on every status write |

States, and who moves each one:

```
proposed --(the user approves plan)--> approved --(dispatcher)--> running
running --(implementer)--> needs_review --(the user: Push)--> pr_open
pr_open --(watcher sees merge)--> merged --(watcher sees Linear done)--> done
any --(the user)--> cancelled        running --(watcher: no activity)--> stalled
```

Code enforces the moves. `bin/tasks` refuses any move not in this table, the same way `bin/events` refuses unknown dispositions.

### 2. Dispatch: how a Linear issue becomes a task

1. **Trigger.** The user adds the Linear label `fleet:build` to an issue (or asks the chief in its pane). The watcher already polls Linear, so it adds an `eng/build_request` event.
2. **Plan.** The chief sends the issue to the lane's implementer agent in **plan mode only**. The agent reads the issue, the repo and related PRs, and writes `out/plans/<task>.md` with what changes, where, how it will be tested, and the risks.
3. **Approval.** The chief makes a board card with the plan and an **Approve plan** button. Approving moves the task to `approved`.
4. **Start.** A dispatcher (part of the watcher, plain code) sees `approved`. It creates a worktree at `~/fleet/work/<task>` on branch `fleet/<linear-id>-<slug>` from the repo's main, then opens a Rex window named after the task:
   `claude --agent <lane> --name <task> --permission-mode auto` with the plan as the first message.

Each implementer runs in its own visible Rex tab. The user can watch or type into it, and its state survives in files if it dies.

### 3. Implementer agents (lanes)

Ported from the Grok eng pod, as `.claude/agents/*.md`, all on Opus:

| Agent | Owns (paths in the main repo, config `tasks.lanes`) | From Grok |
|---|---|---|
| `lane-graph` | data model, storage, search index | Greta Graph |
| `lane-sync` | integration mappings, ingest, sync jobs | Silas Sync |
| `lane-platform` | infra, CI, platform | Piper Platform |
| `lane-surfaces` | web app and product surfaces (uses the repo's design skill) | Sunny Surfaces |

Each one gets the repo's engineering standards and footguns list as skills. Rules from Grok that carry over: one problem per PR, and side findings become Linear issues as **proposals on the board**, never filed directly.

The chief does Cody's job (routing by path ownership), so there is no separate eng manager agent.

Hooks for implementers (`FLEET_ROLE=implementer`):

- **Allowed:** edits inside its own worktree, tests, `git commit` on its own branch, read-only `gh`.
- **Blocked:** `git push`, any `gh pr` write, edits outside its worktree, Linear and Slack writes.
- **Stop hook:** the agent can't end a turn without writing its status (`bin/tasks status <id> "<what happened, what's next>"`). This is how the board and the stall check know where each task is.

When it's finished, the implementer runs the repo's checks, commits, writes a summary to `out/plans/<task>.result.md` and moves the task to `needs_review`.

### 4. The push gate

A `needs_review` task shows on the board with the diff stats, the summary and test results. **Push & open draft PR** runs plain code (not an agent):

1. `git push` the branch.
2. `gh pr create --draft` with a body built from the plan and result, following the user's PR style rules (Fixes END-####, `--body-file`).
3. Record the PR URL and move the task to `pr_open`.

Agents never push. The push happens only because the user clicked.

### 5. Done, and stalls

The watcher gets a `tasks` source (plain code, `gh` and the Linear API, no tokens):

- **PR state.** It checks CI, review state and merged/closed for every `pr_open` task. CI failures and requested changes become events, and the chief can send the task back to its implementer (`running` again, same worktree).
- **Done.** `merged` once the PR merges. `done` once the Linear issue is in a completed state too. The board shows `merged` tasks with an open Linear issue as "needs Linear update" until the user closes it.
- **Stalls.** A `running` task with no status write for 2 hours, or a `pr_open` task with no change for 2 working days, becomes `stalled` and raises an event.
- **Cleanup.** The worktree is removed 3 days after `done` or `cancelled`.

### 6. Projects

This replaces Parker and the three temp PM bots, and fixes "projects get lost in chats".

- **Canonical home stays Linear GTM** (initiative, then project, then issue), as in the Grok setup.
- `state/projects.json` lists the projects the user is tracking: Linear ID, goal, acceptance criteria and owner.
- `out/projects/<slug>.md` is one status page per project. The chief rewrites it from the live sources (tasks, Linear, events) each morning: health, what moved, what's blocked, next step, open tasks with links.
- **Project tag on everything.** Events, cards and tasks carry a `project` field, so digests and the board group by project. This ports `project-threads-and-tags`.
- **New projects.** Port `temp-project-pm-bot`. When the user starts something big (over 2 weeks, over 5 steps, or with a customer or deadline), the chief proposes a project record and status page instead of a new bot.
- **Linear updates.** The chief drafts Linear project updates. The user posts them from the board.

### 7. Board changes

Builds on the board spec already in progress:

- **Tabs:** Cards, Tasks, Projects.
- **Task cards:** state, lane, last status line, links to the Rex tab, worktree, plan and PR. Buttons are Approve plan, Push & open draft PR, Send back (with a note), Cancel.
- **Project pages:** the status page with its open tasks and cards.

## Grok Bot migration map

| Grok bot | Claude fleet | When |
|---|---|---|
| The agent (triage, standup) | chief, 8am digest | done |
| Paulie (prep) | `prep` subagent | done (prep blocks still open, see questions) |
| Samantha (commitment sweep) | chief 5:30pm sweep into promises and Linear | phase 2 |
| Parker, 3 temp PMs | projects (section 6) | phase 2 |
| Cody + 4 lanes | chief routing + lane agents (sections 2 to 5) | phase 1 |
| Ronnie (PR reviews) | `reviewer` agent on `review_request` events, review in a worktree, comments posted from the board | phase 1 |
| Charlie (feature digest) | line in the 8am digest from `gh` | phase 3 |
| Dani (usage analytics) | `data` subagent with BigQuery | phase 3 |
| Damon (design) | a design-system skill, available to every agent | phase 3 |
| Xavier (X scout) | retire, or a cloud `/schedule` task | phase 3 |
| Chuck (other teams' agents) | chief over Slack | phase 3 |
| Dr. Eggbot (bot builder, health checks) | retire. Failure alerts and a weekly transcript review cover health checks | phase 3 |

## Phases

1. **Phase 1, engineering (about 1 week).** Task ledger, dispatch, two lanes to start (`lane-graph`, `lane-sync`), the push gate, the done and stall checks, Ronnie's reviewer. Grok eng pod stays on as a fallback.
2. **Phase 2, projects and commitments.** Projects, status pages, board Projects tab, commitment sweep. Turn off Parker, the temp PMs and Samantha.
3. **Phase 3, the rest.** Remaining bots, then turn off Grok Bot.

Each phase ends with a week of both fleets running before turning the Grok bots off.

## Cost

Implementer runs are full Opus sessions and will be the biggest cost by far, against the subscription's usage limits. Controls:

- At most 3 tasks `running` at once (config `max_running`). Others wait in `approved`.
- Plans are cheap and always come first, so the user rejects bad ideas before any long run.
- The board shows the 5-hour and 7-day usage from the chief's status bar.

## Open questions

1. ~~**Trigger.**~~ Decided 2026-11-23: the `fleet:build` Linear label is the trigger.
2. ~~**Repos.**~~ Decided 2026-11-23: one main repo (`tasks.default_repo`) plus a few smaller ones, all in `tasks.repos`. Lanes cover main-repo paths. Tasks in the other repos go to a general `lane-tools` implementer (to add in section 3).
3. ~~**Model for implementers.**~~ Decided 2026-11-23: Opus for every lane and every task.
4. ~~**Concurrency.**~~ Decided 2026-11-23: start at 3 running tasks (config `max_running`), revisit after a week of usage data.
5. ~~**Prep blocks.**~~ Decided 2026-11-23: yes. One narrow hook exception: the chief may call `create_event` only for a 15-minute event titled `Prep: <meeting>` with no attendees, ending at or before the start of an external meeting on the user's own calendar. Every other calendar write stays blocked.
6. ~~**Notion.**~~ Decided 2026-11-23: Linear only. The Claude fleet never reads or writes Notion Projects. Retire the Notion dual run when Parker is turned off in phase 2.
