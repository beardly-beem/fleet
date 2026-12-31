#!/usr/bin/env bash
# Encrypted backup of everything the fleet needs to resume on another Mac, except out/ and repos/:
# memory/, accounts/, state/, config.json, config.guard.json and .claude/settings.local.json.
#
#   scripts/backup.sh             write fleet-backup-<UTC stamp>.tar.age to backup.destination
#   scripts/backup.sh --dry-run   list what would go in, write nothing
#
# config.json "backup": {"recipient": "age1...", "destination": "<folder>", "keep": 14}
# The archive is streamed straight into age, so no plain copy ever touches disk.
# Restore on the other Mac with: ./bootstrap.sh --restore <archive>
# The destination must be storage approved for customer data. iCloud is refused.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"

dry_run=0
[[ "${1:-}" == "--dry-run" ]] && dry_run=1

cfg() {
  python3 -c 'import json,sys; c=json.load(open("config.json")).get("backup", {}); print(c.get(sys.argv[1], sys.argv[2]))' "$1" "$2"
}

[[ -f config.json ]] || { echo "backup: no config.json in $root" >&2; exit 2; }
recipient="$(cfg recipient "")"
destination="$(cfg destination "")"
keep="$(cfg keep 14)"

if [[ -z "$destination" ]]; then
  echo "backup: config.json backup.destination is empty. Set it to a folder on storage approved for customer data (not iCloud). Nothing was written." >&2
  exit 2
fi
destination="${destination/#\~/$HOME}"
case "$destination" in
  *"Mobile Documents"*|*iCloud*|*CloudDocs*)
    echo "backup: $destination is iCloud, which must not hold customer data. Pick another destination." >&2
    exit 2 ;;
esac
if [[ -z "$recipient" || "$recipient" != age1* ]]; then
  echo "backup: config.json backup.recipient must be an age public key (age1...). Create one with: age-keygen -o ~/.config/fleet/backup-key.txt" >&2
  exit 2
fi
command -v age >/dev/null || { echo "backup: age is not installed. Run: brew install age" >&2; exit 2; }

items=()
for p in memory accounts state config.json config.guard.json .claude/settings.local.json; do
  [[ -e "$p" ]] && items+=("$p")
done
[[ ${#items[@]} -gt 0 ]] || { echo "backup: nothing to back up" >&2; exit 2; }

if [[ $dry_run -eq 1 ]]; then
  echo "would back up from $root: ${items[*]}"
  echo "would write to: $destination/fleet-backup-<stamp>.tar.age (keep newest $keep)"
  exit 0
fi

[[ -d "$destination" ]] || { echo "backup: $destination does not exist or is not mounted" >&2; exit 2; }
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
out="$destination/fleet-backup-$stamp.tar.age"
tar -czf - --exclude '__pycache__' --exclude '*.lock' "${items[@]}" | age -r "$recipient" -o "$out.partial"
mv "$out.partial" "$out"
echo "backup: wrote $out"

# Keep the newest $keep archives. Only files this script names are ever removed.
ls -1t "$destination"/fleet-backup-*.tar.age 2>/dev/null | tail -n +"$((keep + 1))" | while read -r old; do
  rm -f -- "$old"
  echo "backup: removed old $old"
done
