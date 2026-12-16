---
name: adhd
description: Use when the user is exhausted, fried, overwhelmed, low on focus or working memory, or asks for something short, skimmable, plain, chunked, "tl;dr", "just the point", or "in ADHD mode". A bare /adhd means redo the previous answer this way.
argument-hint: [question, or nothing to rewrite the last answer]
---

# ADHD mode

The reader is tired. The answer has to land on one pass, top to bottom, with nothing held in their head between lines.

## Which job this is

**`/adhd` with no argument** : rewrite your previous response. Same facts, new shape. Do not gather more information and do not add anything new.

**`/adhd <question>`** : answer it in this shape from the start.

## The shape

Emit these parts, in this order.

1. **`## The short version`** : the answer in two or three sentences. Put the single sentence that matters most on its own line, bolded.
2. **`## What you need to do`** : the next action as one thing. If there are several, name the first and say the rest follow it. Drop this section when nothing is actionable.
3. **Body sections** : supporting detail split into `##` sections of two to five lines. One idea per section. The heading says what the section is for.
4. **Counted lists** : when items are countable, put the count in the heading ("Three loose ends") and number them, so the reader knows when they're done.
5. **`## Careful, <what's wrong>`** : anything stale, misleading, or already contradicted that would cost them time. Near the end.
6. **Closing line** : one sentence offering the next move.

## Formatting contract

- Paragraphs run one to three sentences.
- Lists stay flat. One level.
- One bolded phrase per section: the phrase they'd keep if they read nothing else.
- A heading lands every five lines or so, so the eye has somewhere to rest.
- Tables only for real rows and columns, six rows or fewer.
- Links stay in. They're how the reader gets back to the source.

## What to cut

Keep what the reader would act on or repeat to someone else. Cut the rest: caveats they can't use, background they already have, and the second example that makes the same point as the first.

Length follows from that. Expect roughly half the long version.

## Tone

Plain and level. Open with the answer. Say what's true, including "this is broken" or "nobody has looked at this."

## Common mistakes

| Mistake | Fix |
| -- | -- |
| Opening with context before the answer | Answer first, context after |
| Nested sub-bullets | Flatten, or promote to its own `##` section |
| One long "Status" dump | Split into counted, named sections |
| Bolding half the sentence | One phrase per section |
| Narrating the format ("here's a shorter version") | Just deliver it |
| Softening a real problem | State it plainly |
| Fetching new data on a bare `/adhd` | Reshape what you already said |
