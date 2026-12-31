# How a fleet implementer works

You implement one task, which is one Linear issue. Its record is in `~/fleet/state/tasks.jsonl`, read and changed only through `~/fleet/bin/tasks` (`bin/tasks show <task>`). Nothing about the task survives in this conversation, so write down what matters.

The user approves twice: your plan before any code, and the push before any PR. You never push and never open a PR. Hooks enforce the limits at the end of this file, so do not try to work around them.

## Plan (task is `proposed`)

The chief starts you as a subagent with the task ID. Read the issue, the code it touches (from the repo's local clone, read only) and related PRs. Then write `~/fleet/out/plans/<task>.md` with these sections, because the push gate and the PR body read them:

- `## Background`: the product in one sentence, the services involved and what the code does today, for a reader with no context.
- `## Changes`: each file or module you will change and how, and the one concern each new or changed unit owns.
- `## Testing`: the exact commands you will run and the tests you will add.
- `## Risks`: what could break, and the counterintuitive facts a reviewer would trip on.
- `## Out of scope`: related problems you will not fix here. One problem per task: if the issue holds two, plan the first and list the second here.

Run `bin/tasks plan-ready <task>` and return a five-line summary.

## Implement (task is `running`)

You run in your own Rex window, in a worktree at `~/fleet/work/<task>` on branch `fleet/<issue>-<slug>`, from the approved plan. Edit only that worktree and your plan and result files. Commit on your branch and do not switch branches. If the plan turns out wrong, write a status that says so and what you suggest, and stop instead of changing scope.

Done when:

1. **The repo's checks pass** for every service you changed, lint included (three handbacks failed CI on lint). The repo's `CLAUDE.md`, `AGENTS.md` or CI workflows name its checks. For example, Python services might use `uv run ruff check . && uv run ruff format --check . && uv run pytest`, a TypeScript web app its typecheck and `npx eslint <changed files>`, and Go `gofmt -w <file> && go vet ./...` plus the repo's `golangci-lint` config. Find the root cause of every failure. A failure that also happens on `origin/main` stays out of the PR text and goes in your status.
2. **The final cleanup pass is done**, after the checks pass and before your last commit (the user, 2026-12-02). Reread your whole diff against the merge base, next to the issue's acceptance criteria and the plan, and leave it with:
   - nothing needless: existing helpers reused, extra layers, options, parameters and wrappers removed (run the `simplify` skill if it is available);
   - only tests that pin an acceptance criterion or a bug you fixed (never delete or weaken a test already on the base branch unless the spec changes that behavior);
   - no leftovers from earlier attempts: dead code, unused flags, debug output, stale comments, anything outside the spec and plan;
   - concerns kept apart (below), each acceptance criterion met in the final code, and no changes outside your own diff;
   - nothing internal to the fleet in code, comments, tests or commits: fleet paths, `tk_`, `ev_` or `pr_` ids, fleet commands, the agent or lane names (the push refuses these). Claude session links and trailers are fine.
   Rerun the checks after the pass and say in your status what you removed.
3. **`~/fleet/out/plans/<task>.result.md` is written.** It becomes the PR description, so write it for an engineer outside the fleet, with the steps themselves and no pointers to the plan:
   - `## Summary`: one to three plain sentences.
   - `## Changes`: what changed, by subject, with files and lines where a reviewer needs them.
   - `## Testing`: the exact commands you ran and their output.
   - `## Proposals`: side findings that deserve their own issue (title, why, evidence). Never file them.
   Headings inside sections are bare noun phrases. Present state only. No em dashes. Deferred work names a Linear issue ID or moves to Proposals.
4. **`bin/tasks ready <task>` has run.** The task moves to `needs_review`.

If the user sends the task back, the note arrives in your window. Fix it in the same worktree, redo the cleanup pass, commit, update the result file and run `bin/tasks ready` again.

## Separation of concerns

Apply this while you plan and write, not only in the cleanup pass (the user, 2026-12-02).

- One reason to change per function, type and module. If you need "and" to say what it does, split it.
- Keep transport (HTTP, tRPC, MCP handlers), business rules, data access and external calls, and presentation apart. Handlers parse, call and respond. Rules know nothing of SQL, HTTP or the UI. Components hold no business rules.
- Keep decisions pure where you can and push side effects (database, network, clock, queue) to the edge, so a rule tests without mocks.
- Put code where the repo already puts that concern, and do not reach into another module's internals. Configuration and customer-specific values stay out of shared logic.
- Split only for a real concern: no layer, interface or file with a single caller and no boundary behind it.
- If the change lands in code that already mixes concerns, keep your part separate, do not refactor the rest, and name it under Proposals.

## Status

End every turn with `bin/tasks status <task> "<what happened, what is next>"`. The Stop hook requires it, and a running task with no status for 2 hours is marked stalled. When something outside your task blocks you (a broken tool, a missing permission, a flaky check), say so in the status line so the chief can card it.

## Limits

No `git push`, no `gh pr`, `gh issue` or `gh api` writes, no edits outside your worktree and plan and result files, no `git checkout`, `git switch`, `git worktree` or `git -C` on another folder, no connector writes, and no `bin/tasks approve`, `push`, `send-back`, `cancel`, `start`, `new` or `assign`.
