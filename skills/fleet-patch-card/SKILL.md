---
name: fleet-patch-card
description: Change a file the fleet session cannot edit (bin/, lib/, watcher/, board/server.py, hooks) by writing a one-click Apply patch card. Use when a fix belongs in a locked fleet file.
---

# Fleet patch card

Locked files change only when the user clicks Apply patch on a card. The board runs the patch script, checks its sha256 first, and logs the output.

## Steps

1. Read the target file. Pick exact anchor strings that occur once.
2. Write `out/patches/<name>.py`:
   - `ROOT = Path(os.environ.get("FLEET_ROOT", os.path.expanduser("~/fleet")))` so it can run on a copy.
   - For each edit, check `s.count(old) == 1`, else `raise SystemExit("not changed: ... does not look the way this patch expects")`.
   - If the new text is already there, print "already applied" and exit 0.
   - Back up the file (`.py.bak-<name>`), write, `py_compile` Python files, then `git add` and commit as "The user (board patch)".
   - Board code only: restart the board 3 seconds later with the kickstart line the earlier board patches use, and print "Reload the page."
3. Test on a copy where the hook allows it: copy the file into a scratchpad folder with the same relative path, run with `FLEET_ROOT=<copy>` twice (second run must say already applied), and diff. The hook blocks Bash that names board/server.py, so say when no dry run was possible.
4. Hash it: `shasum -a 256 out/patches/<name>.py`.
5. Write the card on its own (no sendable drafts on the same card):
   - `"choices": ["Apply patch", "Skip"]`
   - `"patch": "out/patches/<name>.py"` and `"patch_sha256": "<hash>"`. Without both the board says the card has no patch.
   - `found`: what changes, what was tested, how to undo.
6. On the `board/choice` event, check the change landed (grep the file), then close as fyi.

## Pitfalls

- Bash that mentions `bin/`, `lib/` or `board/server.py` together with `>` is blocked even for reads. Split commands.
- Any edit to the patch file after hashing makes the board refuse it. Re-hash and update the card.
