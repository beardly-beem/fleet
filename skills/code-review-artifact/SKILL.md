---
name: code-review-artifact
description: Review a pull request, branch, or fixed-point diff by extending the installed mattpocock code-review skill with a complete PR-discussion gate and a plain-English HTML teaching artifact built from evidence-left, reasoning-right finding cards. Use when the user invokes $code-review-artifact or asks for a code review walkthrough that explains current code snippets, prior review comments, Standards findings, and Spec findings.
---

# Code review artifact

Compose the installed `mattpocock-skills:code-review` workflow with the personal rules below. Keep this skill as a small overlay so upstream review improvements remain visible and local presentation choices remain owned here.

## Load the sources

1. Locate the active `mattpocock-skills:code-review` skill in the available skill catalog and read its `SKILL.md` completely before reviewing code.
2. Treat that skill as the base review process. Apply this skill where it adds detail or overrides the base.
3. If a design-system skill is installed, read and invoke it before creating or restyling the HTML artifact.
4. Stop and report the missing dependency if the code-review skill is unavailable. Do not reconstruct either contract from memory.

## Resolve and pin the target

Accept either:

- A PR URL or number: resolve its repository, base SHA, head SHA, metadata, complete patch, and commit list.
- A git fixed point: follow the upstream fixed-point workflow.

Fail early on a missing ref, inaccessible PR, or empty diff. Pin the head SHA so all later code reads and snippets describe one revision.

## Complete the PR discussion gate

For a PR, retrieve and read all existing discussion in the parent review session before forming recommendations or spawning review sub-agents:

- PR title, body, author, base and head, status, and linked issues or specs.
- Every top-level conversation comment, including bot comments and edited bodies.
- Every submitted review and its body and state.
- Every inline review thread, including each reply, file and line anchors, diff hunk, author and time, and resolved or outdated state.
- Current head code around every commented location.

Use a thread-aware source and exhaust pagination. Preserve authored comment text in a lossless discussion record instead of reducing it to a summary before the reviewers read it. Large machine logs may stay in that record, but surface their outcome and failure sections.

Create a context inventory with counts for top-level comments, submitted reviews, inline threads, unresolved threads, and outdated threads. Reconcile every prior concern against the pinned head:

- **Open:** still reproducible.
- **Addressed:** resolved or no longer reproducible.
- **Outdated:** attached to superseded code; verify its replacement.
- **Informational:** no change requested.
- **Conflicting:** disagrees with another comment, the spec, or a repository standard.

This is a hard gate. Stop and name the missing context when a discussion surface is unavailable or pagination is uncertain. For a non-PR local diff, state that no PR discussion exists and continue.

## Run the two-axis review

Follow the upstream skill for spec discovery, standards discovery, the Fowler smell baseline, and parallel Standards and Spec reviews. Add these requirements:

- Search linked issues and specs from the PR body and full discussion before commit messages or local spec paths.
- Read the root instructions and the nearest instructions governing every changed file.
- Give each review sub-agent the pinned target, complete patch or diff command, commit list, lossless discussion record, and context inventory.
- Instruct each reviewer to verify prior concerns on the pinned head and avoid reopening an addressed issue unless it regressed.

Require every finding to include:

- Title and axis.
- Current file path and line or hunk.
- A focused current-head code snippet.
- Severity and whether it is a hard violation or judgement call.
- Prior-discussion status: `new`, `open prior comment`, `addressed prior comment`, or `conflicts with prior discussion`.
- What the code does now, why it matters, and the smallest useful recommendation.

Keep Standards and Spec separate and in their original order. Name the related prior thread when a finding overlaps existing discussion. Treat an addressed concern as current only when the pinned head regressed it.

## Create the teaching artifact

Create one self-contained `.html` file outside the reviewed branch unless the user asks otherwise. Use the host artifact directory when supplied, or a temporary directory.

Follow the design-system skill's standalone HTML path when one is installed. Do not copy design-token values into this skill. Do not name the design system inside the artifact.

The artifact must work without a build, network access, external scripts, external fonts, or external assets. Make it responsive and accessible. Escape all code, comment, and spec text before inserting it into HTML.

Keep this information structure unless a section has no source material:

1. **Header:** PR identity, one-sentence purpose, pinned revision, change size, discussion state, and total findings.
2. **At a glance:** what changed, current review state, and finding counts by axis.
3. **Validation gap:** include only when preview, runtime, test, or other required evidence is missing.
4. **What the code is doing:** show two to four representative current-head snippets and explain the data flow in plain English.
5. **Prior discussion:** show a compact table of human and automated concerns with resolved and outdated state. Put long bot output behind `<details>`.
6. **Standards findings:** keep the Markdown report order.
7. **Spec findings:** keep the Markdown report order.
8. **Footer:** target link, context-gate state, pinned revision, and whether code or PR state changed.

### Mandatory finding-card layout

Use one bounded teaching card for every Standards and Spec finding. Treat this as the artifact's core visual grammar, not an optional presentation variant. Do not scatter a finding's code, explanation, and recommendation across separate page sections.

Build each card with these regions:

1. **Header band:** place the finding title at upper left and its exact source provenance directly below it. Put a compact, right-aligned badge group on the same band in this order: severity, axis, hard violation or judgement call, and prior-discussion status.
2. **Evidence pane:** use the left side of the card for the current-head code evidence. Give it slightly more than half the desktop width. Show line numbers, preserve exact code, and keep horizontal scrolling inside this pane. When the finding depends on both a standard and implementation code, include both focused excerpts in this pane with an explicit ellipsis or labeled separator between them.
3. **Reasoning pane:** use the right side for three vertically stacked, plain-English blocks labeled exactly **What this does**, **Why it needs review**, and **Recommended change**. Keep each block concise and make the causal relationship understandable without reading the code.
4. **Responsive form:** at narrow breakpoints, stack the evidence pane above the reasoning pane while preserving the header metadata and badge order. Never let the code force the page itself to overflow horizontally.

Visually separate the two desktop panes with a border or equivalent structural divider. Use a compact card with no large empty gutters. Reuse the same card anatomy and spacing across both review axes so the reader learns one pattern.

For each finding, show:

- File and line or hunk.
- A focused current-head snippet, normally 6 to 20 lines.
- **What this does:** one or two short sentences.
- **Why it needs review:** the concrete user, system, maintenance, or spec risk.
- **Recommended change:** the smallest useful fix in one or two short sentences.
- Severity, axis, and prior-discussion badges.

Use plain English for a reader who does not write production code for a living. Define needed technical terms in place. Prefer direct cause and effect. Do not invent a finding to make the artifact interesting.

Syntax-highlight every walkthrough and finding snippet with static inline markup and CSS. Do not load a runtime highlighter or CDN. Distinguish comments, strings, keywords, types or JSX components, function or property names, and literals where the language supports them. In each finding snippet, also mark the smallest line or lines that cause the concern with a visible line treatment and a border or text label so color is not the only signal. Keep copied code exact and readable when styles are unavailable.

In the evidence pane, give causal lines a warm review treatment: a distinct background, a left accent, and a visible text label such as `Review line`. Apply the treatment only to the smallest necessary line range. Color must never be the only signal.

If there are no actionable findings, say so and use the walkthrough to explain what was reviewed and which prior concerns are already addressed.

## Finish

Return the normal Markdown review and a clickable absolute path to the artifact. End with:

- Standards finding count and worst Standards issue.
- Spec finding count and worst Spec issue.
- Discussion inventory and whether the gate was complete.
- Artifact path.

Do not choose one winner across the two axes.

## True up with upstream

Use this procedure when the user asks to true up, sync, or compare this personal skill with the plugin source:

1. Read `references/upstream-baseline.md`. It is the exact upstream `code-review` snapshot last reconciled with this overlay.
2. Resolve and read the active installed `mattpocock-skills:code-review` skill.
3. Diff the baseline against the active upstream skill. Report upstream additions, removals, and changed behavior before editing this skill.
4. Port compatible upstream process improvements into this overlay only when the upstream base cannot supply them at runtime.
5. Preserve these local requirements unless the user changes them: complete PR discussion gate, pinned-head reconciliation, plain-English artifact, stable section order, design-system invocation, static syntax highlighting, and exact-line finding markers.
6. Validate this skill after edits. Then replace the baseline with the active upstream source and update the recorded commit or version below.

Current baseline: `mattpocock/skills` commit `2ab958093e83e0ec752e6c1c5932da465bf23e0c`, captured 2026-08-04.
