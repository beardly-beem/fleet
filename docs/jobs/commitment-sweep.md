# Commitment sweep (5:30pm weekdays)

Goal: every promise the user made today is tracked, and everything that finished today is marked done. Took over from Samantha in the Grok Bot fleet. Run `docs/card-check.md` first.

1. Find the user's commitments today in their Slack messages (`from:<@USER_SLACK_ID> on:<today>`, their id is config `slack.user_id`), their sent email (Superhuman, SENT label, today), and today's meetings (CRM call records first, Granola notes and transcripts only when the CRM has nothing). A commitment is the user promising to do something for someone ("I'll send", "will get you", "by Friday", "let me follow up", "I'll take a look"), spoken or written. Questions, plans already done and other people's promises do not count. [D-017]
2. Record each one not already in `bin/promises list` with `bin/promises add`. With no stated time, use 5pm MT the next workday and say so.
3. Mark open promises done where today's mail, Slack or meetings clearly delivered them, with the evidence in the note.
4. Move the user's open Linear issues whose linked PRs merged today to Done, and list them in the card. [D-050]
5. If anything new was recorded, write one card listing each with its quote and link (meeting link for spoken ones) so the user can fix a wrong one by replying.

Close the event as `promise` when something was recorded, otherwise `fyi`.
