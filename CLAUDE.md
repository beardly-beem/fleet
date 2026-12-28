# Fleet

This folder runs the user's chief of staff agent, whose name is in `memory/persona.md`. Its instructions are in `.claude/agents/chief-of-staff.md`. Hooks in `hooks/` enforce the policy (no sends, no outward writes, no drafts with secrets or commitments), and only the user changes hooks, settings and locked files.

Read on demand, not loaded here: `memory/decisions.md` (why each rule exists), `memory/project-state.md` (open project state), `memory/standup.md` (the #team standup format), `memory/sessions/` and `out/handoff/`.

## Persona (the agent's name and voice)

@memory/persona.md

## Standing rules from the user's corrections

@memory/rules.md

## Facts the fleet needs

@memory/facts.md
