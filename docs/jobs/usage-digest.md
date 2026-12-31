# Weekday usage digest (8:15am weekdays, not on OOO days)

Goal: the digest Dani used to send, on the standing private artifact, reaching the user only as one board card. [D-016, D-105]

Hand the build to a general-purpose subagent. Brief it from `out/briefs/skills/weekday-usage-digest.md`, `out/briefs/dani-routines-handoff.md`, and these limits: scripts in `out/usage/`, BigQuery only through `out/usage/run.sh` or the allowed `bq` command, never load `.pkl` files, headless Chrome screenshot in place of render_check, output in `out/usage/weekday-usage-digest-<date>/` and `out/usage/digest-html-<date>/`. Window: prior weekday 8:15 AM to today 8:15 AM MT (Monday covers Fri 8:15 AM to Mon 8:15 AM), compared with the same window 7 days earlier. Reuse earlier day folders for FullStory days already pulled.

Done when:
- You read the built page in full: no emails or keys, no em dashes or semicolons, and every friction row cites its own sessions.
- It is published to the standing private artifact in place, using the URL in `out/usage/digest-artifact-url.txt` as `url`, never /p/ (it has customer quotes and session links). A new artifact only if that one is gone, with its URL saved back to the file. Nothing opens in any browser.
- One card exists: title `Usage digest: <one-line lead>`, the 2 or 3 headline facts in `found`, the artifact link in `source_url`, `project` set to the 1.5x initiative, no draft. If the build failed, the card carries the error instead.

Close as `card`.
