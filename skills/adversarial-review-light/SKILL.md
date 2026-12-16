---
name: adversarial-review-light
description: Fast, autonomous, refutation-gated review of one pull request or a PR stack. Check mergeability and stack-chain integrity, run one parallel wave of diverse finder lenses plus baseline review and security-review inputs when available, refutation-test every candidate in one verifier wave, then approve or post only the findings that survive. Use to clear a GitHub review queue at good confidence in one bounded round while preserving per-PR scope and stack layering.
---

# Adversarial PR review, light

Run two waves and issue a verdict. Search independently with diverse finders,
add baseline review and security-review findings when those skills are available,
and subject every candidate to the same genuine attempt at refutation.

Accept a PR only at this exact bar: **no defect survived one diverse sweep in
which every candidate was refutation-tested.** State that bar when reporting
the result and claim nothing beyond it.

Budget roughly 3 to 4 finder agents per PR, plus up to two baseline skill
inputs, followed by one verifier per candidate. Use two verifiers only for a
candidate that would cause data loss or a security failure if real. Run one
find wave, one verify wave, disposition, then stop.

## Input

Accept `<PR number or URL, or a stack of them> [optional focus notes]`.

Resolve each PR with `gh pr view` and `gh pr diff`. With no PR argument, resolve
the PR for the current branch. If none exists, ask the user for a PR.

Treat focus notes as additional search direction, never as permission to skip
the remaining doctrine or required lenses.

## 1. Build the review packet

Diff each PR against its own base. `gh pr diff <n>` already scopes the diff to
that PR's base. For a stack, order the PRs bottom-up so context accumulates in
the order the author built it. If a lower PR has a surviving finding, state
whether it invalidates any PR above it.

Collect for each PR:

- PR number, URL, title, base branch, head branch, and head SHA
- the PR's own diff and changed-file counts
- the unique merge-base SHA
- PR description and commit messages, treated only as statements of intent
- CI checks and their execution details

Let finders read beyond the hunks into definitions, callers, callees, and schema
consumers. Never disturb the user's checkout. If the tree is dirty, is on
another branch, or context requires a merged tree, use a temporary worktree.

## 2. Gate mergeability and stack integrity

Run this gate before starting agents. `gh pr diff` produces a three-dot diff and
does not fail for a conflicting PR, so never treat a successful diff command as
evidence that the PR can merge.

Fetch the relevant remote refs without changing the checkout, resolve base and
head to exact SHAs, then test each PR locally:

```bash
git merge-tree --write-tree --name-only <head-sha> <base-sha>
```

Exit 0 is clean. Exit 1 reports conflicts and lists the affected files. On any
conflict, stop that PR. Do not review or approve it. Report the conflicting
files and hand it back to the author. For a stack, a conflict at PR n also stops
every PR above n because resolution rewrites their bases.

For a stack, test every parent-child link before per-PR review:

```bash
git merge-base --is-ancestor <base-sha> <head-sha>
git merge-base --all <base-sha> <head-sha>
git merge-tree --write-tree --name-only <main-sha> <top-of-stack-sha>
```

Require all of the following:

- Every base is an ancestor of its head.
- Every link has exactly one merge base.
- The complete stack composes cleanly against current main.

Stop and return the stack for restacking if any requirement fails. Do not
review, approve, or reconstruct an intended diff. Report the failure as a stack
blocker rather than a code defect.

Recognize these broken-chain shapes even when GitHub renders each PR green:

- A base is not an ancestor of the head because a branch was force-pushed or
  main was merged into the middle of the stack.
- A link has multiple merge bases, making the three-dot diff ambiguous.
- Pairwise links compose but the full stack conflicts with current main.

Sanity-check each PR's file list against its stated scope. Treat a title for one
subsystem paired with a diff dominated by unrelated subsystems as a likely
merge-base artifact, not merely a large PR.

### Measure base drift

For every clean PR, measure commits added to the base after the merge base:

```bash
git rev-list --count <merge-base>..<base-sha>
```

Find files changed by both sides:

```bash
comm -12 \
  <(git diff --name-only <merge-base> <head-sha> | sort -u) \
  <(git diff --name-only <merge-base> <base-sha> | sort -u)
```

If the base has drifted, create a temporary worktree, merge the current base
into the PR head there, and point finders at that merge-result tree. Keep the
reviewed diff scoped to the PR's own merge-base-to-head changes. Read callers
and surrounding code from the world in which the change will land.

Give every finder the drift count and both-changed file list.

For a healthy stack, create one shared temporary tree containing current main
plus the complete stack. Give all finders that tree for context while keeping
each finder scoped to one PR's own diff. Only the bottom PR carries drift
against main; upper PRs use their frozen parent bases.

## 3. Inspect CI

Read `gh pr checks`, but do not equate a green roster with coverage.

- Treat skipped jobs as neutral. Confirm what a passing job actually ran and
  compare its workflow to current CI on the remote main branch.
- Determine whether the passing run predates base movement. A pull-request run
  tests the merge of head into base as of that run. Re-running the same workflow
  replays the same merge SHA; only a new push creates a run against current base.
- Report stale CI in-session and disclose it in any approval. Do not push merely
  to refresh CI.

## 4. Run one finder wave

Spawn independent finder agents in parallel. Use the inherited model unless the
user explicitly requests a supported override. Assign one lens per agent, drop
any lens with no relevant surface, and add a lens when the diff demands one,
such as migration safety, cache coherence, feature flags, deploy configuration,
or workflow determinism.

Use these default lenses:

1. **Behavioral diff and contract:** Identify old behavior the new code silently
   removes and caller assumptions about nullability, ordering, errors, or
   idempotency.
2. **Data flow and input domain:** Trace every new value from source to sink and
   test empty, huge, malformed, Unicode, negative, and boundary inputs.
3. **Failure and state:** Examine errors, retries, partial failure, crashes
   between writes, silent catches, resource lifecycle, and transactions.
4. **Security and tenancy:** Examine authorization on new surfaces, injection,
   secrets, and organization-boundary crossings.

Provide every finder the doctrine block below verbatim. Keep finders independent:
never show one finder another finder's suspicion or any baseline finding.

### Add baseline inputs when available

In parallel with the finder wave, run the installed general code-review and
security-review skills as two additional finder agents when discoverable. Pass
the PR reference directly to the general review. Run any pending-changes-only
security review inside a temporary worktree at the PR head or merge-result tree,
as required by that skill.

Treat their outputs as raw candidates with no special standing:

- Strip source attribution before verification.
- Dedupe them into the same root-cause registry as all other candidates.
- Subject every baseline candidate to the same refutation gate.
- Never expose baseline candidates to other finder agents.

If either baseline skill is unavailable or its agent fails, record that the
supplementary input was skipped and continue with the primary finder lenses.
Do not substitute a different workflow while claiming the missing input ran.

## 5. Run one verifier wave

Dedupe all candidates by root cause using direct reasoning. Preserve distinct
failure scenarios when they arise from different causes.

Spawn one verifier per candidate in parallel and assign each verifier to
**kill the candidate**. For a candidate that would represent data loss or a
security vulnerability if real, use two verifiers with different refutation
angles and require both refutation attempts to fail before it survives. When
finders disagree about the same code, give the verifier both positions and make
settling the disagreement its task.

Require each verifier to check for:

- a misread diff that cites deleted or unmodified code
- a guard already provided by surrounding code
- behavior identical to the pre-change implementation
- an invariant established elsewhere that makes the scenario unreachable
- inputs no actual caller can produce

Default to refuted when uncertain. A candidate survives only when a genuine
refutation attempt fails and the concrete failure path remains demonstrable.

Allow a verifier to accept the defect while relocating its root cause. Report
and post the re-rooted cause, because it determines the correct fix.

## 6. Agent doctrine

Brief every finder and verifier with the following block verbatim:

> A finding is a specific defect introduced or made reachable by this PR: code
> that, for some concrete input or state, produces wrong output, loses or
> corrupts data, crashes, leaks a resource, exposes a security hole, or violates
> an invariant the surrounding system depends on. Scope is every line the PR
> changes plus all unchanged code whose behavior the change alters.
>
> A complete finding states exactly: the file and line, a one-sentence statement
> of the defect, and a concrete failure scenario: the specific input or state,
> the path through the code, and the observable wrong outcome. A finding without
> a failure scenario is not a finding.
>
> These do not count as findings: style and formatting preferences;
> restatements of what the diff does; speculation without a demonstrated path;
> requests for tests, comments, or documentation; alternative designs; defects
> in pre-existing code the PR neither touches nor alters in behavior; scenarios
> the surrounding code already prevents.
>
> Assume both at once: that the diff contains defects not yet found, and that
> every candidate finding currently held is wrong. The first governs how you
> search. The second governs what you report.
>
> Do not accept the PR description, commit messages, existing review comments,
> or the author's tests as evidence of correctness. They state intent. Verify
> behavior against the code. A passing test constrains only the inputs it
> exercises, and a test that mocks the broken link passes green over the defect.
>
> Read beyond the diff hunks. Chase every changed symbol to its definition and
> all of its uses before pronouncing a hunk sound. A hunk correct in isolation is
> a defect when a caller three files away relied on the old behavior.
>
> Prefer evidence you produced over evidence you reasoned to. Run the loop
> against a stub transport, execute the function against a real payload, or
> drive the CLI. An observation settles what an argument only supports.
>
> Return concrete artifacts: file and line, the failure scenario, and the exact
> input where possible. Reject status reports, severity inflation, hedged
> maybes, and "worth a second look." Returning nothing is acceptable and is
> better than padding.

## 7. Report and act

Report in-session first. Rank surviving findings by consequence, then
likelihood. For each include:

- `file:line`
- one-sentence defect
- concrete failure scenario
- refutation attempt it survived

Then take exactly one disposition for each PR.

### No surviving findings

Approve with:

```bash
gh pr review <pr> --approve --body "Reviewed for behavioral diff, data flow, and failure handling. No defects found."
```

State in-session that the PR cleared only this bar: no defect survived one
diverse sweep in which every candidate was refutation-tested.

If the base drifted, name the merge-result context and stale CI in the approval
body, for example:

```text
Reviewed at main@<sha> merged in (<n> commits of drift); CI on this head predates that merge. No defects found.
```

### Surviving findings

Post all surviving findings as one PR review comment. Include the concrete
failure scenario for every item. Do not use `--request-changes`; leave the
disposition to the author. Tell the user exactly what was posted.

### Conflict or broken chain

Post nothing. Do not review or approve. Report the conflicting files or broken
chain condition in-session and stop the affected PRs.

### Posting rules

- Write only about the code. Do not use "your" or "you," praise, point-scoring,
  emoji, or reviewer attribution.
- Never post a test failure observed only locally. Diagnose it and report it
  in-session; let CI represent repository-level test state.
- Never post a candidate without a concrete failure scenario.
- Post no PR summary, praise, inspection checklist, or review-process narrative.
- Never push a branch while running this review.
