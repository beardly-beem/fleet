# Monday 1.5x Usage dashboard (9am Mondays, even when the user is out)

Goal: a correct dashboard for last week and a ready file, so the user's launchd job uploads it to /p/ and posts it to #team with no click (their standing approval). You never post it yourself. [D-011]

Start from `out/briefs/dani-routines-handoff.md` and `out/usage/double-usage-dashboard/README.md`.

Done when:
- The week is the last 7 full days ending Sunday, with the topline (weekly active users, interactive sessions, active hours, automated Claude sessions) and the 5 levers computed with the code in `out/usage/double-usage-2026-11-04/`.
- BigQuery ran only through `out/usage/run.sh` or the allowed `bq` command. Staff and the excluded orgs listed in that README are left out. No `.pkl` file was loaded.
- `data.json` was backed up and the new week appended, and `python3 out/usage/double-usage-dashboard/build.py --out out/usage/double-usage-dashboard/dashboard-<week end>.html` built it. Older weeks were not rebuilt. A headless Chrome screenshot shows it renders.
- `out/usage/ready/dashboard-<week end>.json` holds `week_end`, `html` (absolute path) and `text`: a short Slack message with a bold title, the interactive sessions line against the 3,009 target, and 2 or 3 lever bullets, in the Writing rules. The publisher adds the /p/ link.

If you cannot build it, say why on a card (the publisher reports a missing ready file on its own after 90 minutes). Close as `fyi`. When `usage/dashboard_posted` follows, tell the user in one line with the week-over-week highlights. `usage/dashboard_failed` is always a card with the error.
