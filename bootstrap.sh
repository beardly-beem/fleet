#!/usr/bin/env bash
# Set up the fleet from this checkout on a first-time installation. Safe to run again: every
# step checks first.
#
#   ./bootstrap.sh                    do it (asks the onboarding questions on the first run)
#   ./bootstrap.sh --dry-run          print each step and each question, change nothing
#   ./bootstrap.sh --onboard          ask the onboarding questions again and render the answers
#   ./bootstrap.sh --answers <file>   take the onboarding answers from a JSON file (for CI)
#   ./bootstrap.sh --restore <file>   restore memory/, accounts/, state/ and config from a
#                                     scripts/backup.sh archive made on another Mac (asks for
#                                     the age key file)
#
# Expects this checkout at ~/fleet (the agents and hooks use that path).
# Env: FLEET_MAC_REPO (default https://github.com/beardly-beem/fleet-mac.git),
#      FLEET_MAC_DIR (default ~/fleet-mac), AGE_KEY (default ~/.config/fleet/backup-key.txt).
#      FLEET_ONBOARD_<KEY> answers one onboarding question without a prompt, for example
#      FLEET_ONBOARD_NAME="Robin Vale" or FLEET_ONBOARD_EMAIL=robin@example.com (keys below).
set -euo pipefail

FLEET="$(cd "$(dirname "$0")" && pwd)"
FLEET_MAC_REPO="${FLEET_MAC_REPO:-https://github.com/beardly-beem/fleet-mac.git}"
FLEET_MAC_DIR="${FLEET_MAC_DIR:-$HOME/fleet-mac}"
AGE_KEY="${AGE_KEY:-$HOME/.config/fleet/backup-key.txt}"
ONBOARDING="$HOME/.config/fleet/onboarding.json"
ANSWERS=""
DRY=0
TODO=()

say()  { printf '\n== %s\n' "$*"; }
note() { printf '   %s\n' "$*"; }
run() {
  if [[ $DRY -eq 1 ]]; then printf '   would run: %s\n' "$*"; else "$@"; fi
}
manual() { TODO+=("$*"); }

need_macos() {
  [[ "$(uname -s)" == "Darwin" ]] || { echo "bootstrap: macOS only" >&2; exit 2; }
}

# ---------- restore ----------

restore() {
  local archive="$1"
  [[ -f "$archive" ]] || { echo "bootstrap: no archive at $archive" >&2; exit 2; }
  command -v age >/dev/null || { echo "bootstrap: age is not installed. Run ./bootstrap.sh first, or brew install age" >&2; exit 2; }
  [[ -f "$AGE_KEY" ]] || { echo "bootstrap: no age key at $AGE_KEY (set AGE_KEY=<path>)" >&2; exit 2; }
  say "Restore from $archive"
  local existing="" p
  for p in state config.json config.guard.json; do
    [[ -e "$FLEET/$p" ]] && existing="$existing $p"
  done
  if [[ -n "$existing" ]]; then
    note "these already exist and matching files would be overwritten:$existing"
    if [[ $DRY -eq 0 ]]; then
      read -r -p "   Overwrite? [y/N] " yes
      [[ "$yes" == "y" ]] || { echo "bootstrap: restore cancelled" >&2; exit 1; }
    fi
  fi
  if [[ $DRY -eq 1 ]]; then
    note "would run: age -d -i $AGE_KEY $archive | tar -xzf - -C $FLEET"
    note "contents:"
    age -d -i "$AGE_KEY" "$archive" | tar -tzf - | sed 's/^/     /' | head -50
  else
    age -d -i "$AGE_KEY" "$archive" | tar -xzf - -C "$FLEET"
    note "restored. Run ./bootstrap.sh (without --restore) if this Mac is not set up yet."
  fi
}

# ---------- onboarding ----------

# key|question|default|check|"yes" when required, else " (optional)". The answers are saved in
# $ONBOARDING (mode 600).
QUESTIONS=(
  "name|Your full name||name|yes"
  "email|Your work email||email|yes"
  "timezone|Your time zone|@tz|timezone|yes"
  "agent_name|A name for your agent||name|yes"
  "github_user|Your GitHub username||github| (optional)"
  "slack_user_id|Your Slack user id (Profile, More, Copy member ID)||slack_user| (optional)"
  "slack_dm_channel_id|The DM channel id where the agent posts to you||slack_dm| (optional)"
  "crm_name|Your CRM connector's display name|CRM|name|yes"
  "crm_tool_prefix|The prefix its tool names start with|mcp__claude_ai_CRM__|crm_prefix|yes"
  "video_link|Your video meeting link for invites||url| (optional)"
)

onboarded() {
  [[ -f "$ONBOARDING" ]] && ! grep -q "Not set up yet" "$FLEET/memory/facts.md" 2>/dev/null
}

json_get() {  # file key: one string value, empty when the file or key is missing
  [[ -n "$1" && -f "$1" ]] || return 0
  python3 -c 'import json,sys; v=json.load(open(sys.argv[1])).get(sys.argv[2], ""); print(v if isinstance(v, str) else "")' "$1" "$2"
}

system_tz() {
  local link
  link="$(readlink /etc/localtime 2>/dev/null || true)"
  if [[ "$link" == *zoneinfo/* ]]; then echo "${link#*zoneinfo/}"; else echo "UTC"; fi
}

valid() {  # check value: why the value is wrong, or nothing
  case "$1" in
    name)       [[ "$2" =~ ^[^[:cntrl:]\"]{1,80}$ ]] || echo "use 1 to 80 characters, no quotes" ;;
    email)      [[ "$2" =~ ^[^@[:space:]]+@[^@[:space:]]+\.[A-Za-z]{2,}$ ]] || echo "use an address like you@example.com" ;;
    timezone)   [[ "$2" =~ ^[A-Za-z0-9_+/-]+$ && -f "/usr/share/zoneinfo/$2" ]] || echo "use a zone name like America/Denver or Europe/Berlin" ;;
    github)     [[ "$2" =~ ^[A-Za-z0-9]([A-Za-z0-9-]{0,37}[A-Za-z0-9])?$ ]] || echo "use letters, digits and single dashes" ;;
    slack_user) [[ "$2" =~ ^[UW][A-Z0-9]{6,12}$ ]] || echo "a Slack user id starts with U or W, like U0EXAMPLE1" ;;
    slack_dm)   [[ "$2" =~ ^D[A-Z0-9]{6,12}$ ]] || echo "a DM channel id starts with D, like D0EXAMPLE1" ;;
    crm_prefix) [[ "$2" =~ ^mcp__[A-Za-z0-9_]+__$ ]] || echo "a tool prefix looks like mcp__claude_ai_CRM__" ;;
    url)        [[ "$2" =~ ^https://[^[:space:]\"]+$ ]] || echo "use a full https:// link" ;;
  esac
}

step_onboard() {
  say "Onboarding (answers in $ONBOARDING)"
  local q key text default check required env value why reply show answers=()
  for q in "${QUESTIONS[@]}"; do
    IFS='|' read -r key text default check required <<<"$q"
    [[ "$default" == "@tz" ]] && default="$(system_tz)"
    env="FLEET_ONBOARD_$(tr '[:lower:]' '[:upper:]' <<<"$key")"
    if [[ $DRY -eq 1 ]]; then
      [[ "$required" != "yes" ]] && default="${default:-optional}"
      note "would ask: $text${default:+ [$default]} ($key, or $env)"
      continue
    fi
    # An answers file, then the environment, then the last saved answer, then the default.
    value="$(json_get "$ANSWERS" "$key")"
    [[ -n "$value" ]] || value="${!env:-}"
    [[ -n "$value" ]] || value="$(json_get "$ONBOARDING" "$key")"
    while :; do
      if [[ -t 0 && -z "$ANSWERS" && -z "${!env:-}" ]]; then
        show="${value:-$default}"
        read -r -p "   $text${show:+ [$show]}${required/#yes/}: " reply
        value="${reply:-${value:-$default}}"
      else
        value="${value:-$default}"
      fi
      if [[ -z "$value" ]]; then
        [[ "$required" != "yes" ]] && break
        why="an answer is needed"
      else
        why="$(valid "$check" "$value")"
        [[ -z "$why" ]] && break
      fi
      if [[ ! -t 0 || -n "$ANSWERS" || -n "${!env:-}" ]]; then
        echo "bootstrap: onboarding $key: $why (set $env or \"$key\" in the answers file)" >&2
        exit 2
      fi
      note "$why"
      value=""
    done
    answers+=("$key=$value")
  done
  if [[ $DRY -eq 1 ]]; then
    note "would save the answers to $ONBOARDING (mode 600) and fill in memory/facts.md, memory/persona.md,"
    note "config.json (calendar, publish prefix) and config.guard.json (mail, Slack, CRM connector)"
    return
  fi
  mkdir -p "$(dirname "$ONBOARDING")"
  python3 - "$ONBOARDING" "${answers[@]}" <<'PY'
import json, os, sys
path, pairs = sys.argv[1], sys.argv[2:]
answers = dict(p.split("=", 1) for p in pairs)
fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as f:
    json.dump(answers, f, indent=2)
    f.write("\n")
os.chmod(path, 0o600)
PY
  render_onboarding
  note "saved and rendered. Rerun with ./bootstrap.sh --onboard to change an answer."
}

render_onboarding() {
  # Fill the onboarding blocks in memory/ and the user's own values in config.json and
  # config.guard.json. Rerunning replaces what an earlier run wrote.
  python3 - "$FLEET" "$ONBOARDING" <<'PY'
import datetime, json, os, re, sys
from zoneinfo import ZoneInfo
root, a = sys.argv[1], json.load(open(sys.argv[2]))
first = a["name"].split()[0]
zone = datetime.datetime.now(ZoneInfo(a["timezone"])).strftime("%Z")
src = f"(source: ~/.config/fleet/onboarding.json, {datetime.date.today()}; expires: until changed)"
facts = [f"- The user is {a['name']}, called {first}, with work email {a['email']}. {src}",
         f"- The user's time zone is {a['timezone']}. Write times in it with the label {zone}. {src}",
         f"- The agent's name is {a['agent_name']}. {src}",
         f"- The CRM connector is {a['crm_name']}, and its tools start with {a['crm_tool_prefix']}. {src}"]
if a.get("github_user"):
    facts.append(f"- The user's GitHub username is {a['github_user']}. {src}")
if a.get("slack_user_id"):
    dm = f", and the agent posts to them in DM {a['slack_dm_channel_id']}" if a.get("slack_dm_channel_id") else ""
    facts.append(f"- The user's Slack user id is {a['slack_user_id']}{dm}. {src}")
if a.get("video_link"):
    facts.append(f"- Remote invites put the user's video link {a['video_link']} in the location and description. {src}")
persona = [f"# {a['agent_name']}", "",
           f"I am {a['agent_name']}, {first}'s chief of staff. I run in {first}'s fleet on their Mac."]

def block(rel, lines):
    path = os.path.join(root, rel)
    text = open(path).read()
    new = "<!-- onboarding:start -->\n" + "\n".join(lines) + "\n<!-- onboarding:end -->"
    text, n = re.subn(r"<!-- onboarding:start -->.*?<!-- onboarding:end -->", lambda m: new, text, flags=re.S)
    if n == 0:
        text = text.rstrip("\n") + "\n\n" + new + "\n"
    open(path, "w").write(text)
    print(f"   filled the onboarding block in {rel}")

def config(rel, change):
    path = os.path.join(root, rel)
    if not os.path.exists(path):
        print(f"   {rel} does not exist yet, skipped (rerun ./bootstrap.sh --onboard after it is created)")
        return
    cfg = json.load(open(path))
    change(cfg)
    with open(path, "w") as f:
        json.dump(cfg, f, indent=2)
        f.write("\n")
    print(f"   set your values in {rel}")

def main_config(c):
    c.setdefault("calendar", {})["calendar_id"] = a["email"]
    if a.get("github_user"):
        c.setdefault("publish", {})["prefix"] = a["github_user"].lower()

def guard_config(c):
    mail = c.setdefault("mail", {})
    mail["account"] = a["email"]
    domain = a["email"].split("@", 1)[1].lower()
    for section in (mail, c.setdefault("calendar", {})):
        if section.get("internal_domains") in (None, [], ["example.com"]):
            section["internal_domains"] = [domain]
    slack = c.setdefault("slack", {})
    if a.get("slack_user_id"):
        slack["user_id"] = a["slack_user_id"]
    channels = slack.setdefault("bot_post_channels", {})
    if a.get("slack_dm_channel_id"):
        for k in [k for k, v in channels.items() if k == "DM_WITH_YOU_CHANNEL_ID" or str(v).startswith("DM with ")]:
            del channels[k]
        channels[a["slack_dm_channel_id"]] = f"DM with {first}"
    crm = c.setdefault("crm_connector", {})
    crm["name"], crm["tool_prefix"] = a["crm_name"], a["crm_tool_prefix"]

block("memory/facts.md", facts)
block("memory/persona.md", persona)
config("config.json", main_config)
config("config.guard.json", guard_config)
PY
}

# ---------- setup steps ----------

step_brew() {
  say "Homebrew tools"
  if ! command -v brew >/dev/null; then
    echo "bootstrap: Homebrew is missing. Install it from https://brew.sh, then rerun." >&2
    exit 2
  fi
  local f
  for f in python@3.12 node gh gitleaks age uv; do
    if brew list --formula "$f" >/dev/null 2>&1; then note "$f: installed"; else run brew install "$f"; fi
  done
  if brew list --cask 1password-cli >/dev/null 2>&1 || command -v op >/dev/null; then
    note "1password-cli: installed"
  else
    run brew install --cask 1password-cli
  fi
}

step_clis() {
  say "Claude Code and Rex"
  if command -v claude >/dev/null || [[ -x "$HOME/.local/bin/claude" ]]; then
    note "claude: found"
  else
    note "claude: MISSING"
    manual "Install Claude Code: curl -fsSL https://claude.ai/install.sh | bash   (then claude, /login)"
  fi
  if command -v rex >/dev/null || [[ -d /Applications/Rex.app ]]; then
    note "rex: found"
  else
    note "rex: MISSING"
    manual "Install the Rex app into /Applications, open it once, and check rex_bin in config.guard.json."
  fi
}

step_config() {
  say "Config files"
  local pair src dst
  for pair in config.example.json:config.json config.guard.example.json:config.guard.json; do
    src="${pair%%:*}"; dst="${pair##*:}"
    if [[ -f "$FLEET/$dst" ]]; then
      note "$dst: exists, left alone"
    elif [[ $DRY -eq 1 ]]; then
      note "would create $dst from $src (with {{HOME}} filled in)"
    else
      sed -e "s|{{HOME}}|$HOME|g" "$FLEET/$src" > "$FLEET/$dst"
      note "created $dst from $src"
      manual "Fill in every UPPER_CASE and example value in $FLEET/$dst."
    fi
  done
  run mkdir -p "$FLEET/state" "$FLEET/repos" "$FLEET/work" "$FLEET/accounts" "$FLEET/out/cards" "$FLEET/out/board"
  if [[ ! -f "$FLEET/accounts/README.md" ]]; then run cp "$FLEET/docs/accounts-format.md" "$FLEET/accounts/README.md"; fi
}

step_venvs() {
  say "Python venvs"
  # .venv-secrets: Python 3.12 with the 1Password SDK, used by bin/fleet-secret.
  if [[ -x "$FLEET/.venv-secrets/bin/python" ]] && "$FLEET/.venv-secrets/bin/python" -c 'import onepassword' 2>/dev/null; then
    note ".venv-secrets: ready"
  else
    run uv venv --python 3.12 "$FLEET/.venv-secrets"
    run uv pip install --python "$FLEET/.venv-secrets/bin/python" 'onepassword-sdk==0.4.2'
  fi
  # .venv-slack: the system Python with slack_sdk, used by watcher/slack_live.py under launchd.
  if [[ -x "$FLEET/.venv-slack/bin/python" ]] && "$FLEET/.venv-slack/bin/python" -c 'import slack_sdk' 2>/dev/null; then
    note ".venv-slack: ready"
  else
    run /usr/bin/python3 -m venv "$FLEET/.venv-slack"
    run "$FLEET/.venv-slack/bin/pip" install --quiet 'slack_sdk==3.48.0'
  fi
}

config_value() {
  # One dotted key from config.json merged with config.guard.json. Lists print space-separated.
  python3 - "$FLEET" "$1" <<'PY'
import json, os, sys
root, key = sys.argv[1], sys.argv[2]
cfg = {}
for name in ("config.json", "config.guard.json"):
    path = os.path.join(root, name)
    if os.path.exists(path):
        for k, v in json.load(open(path)).items():
            cfg[k] = {**cfg[k], **v} if isinstance(v, dict) and isinstance(cfg.get(k), dict) else v
for part in key.split("."):
    cfg = cfg.get(part, "") if isinstance(cfg, dict) else ""
print(" ".join(map(str, cfg)) if isinstance(cfg, list) else cfg)
PY
}

repos_from_config() {
  # name<TAB>remote<TAB>path for each tasks.repos entry, from config.json merged with config.guard.json.
  python3 - "$FLEET" <<'PY'
import json, os, sys
root = sys.argv[1]
cfg = {}
for name in ("config.json", "config.guard.json"):
    path = os.path.join(root, name)
    if os.path.exists(path):
        for k, v in json.load(open(path)).items():
            cfg[k] = {**cfg[k], **v} if isinstance(v, dict) and isinstance(cfg.get(k), dict) else v
for name, r in cfg.get("tasks", {}).get("repos", {}).items():
    if "YOUR-ORG" in r.get("remote", ""):
        continue
    print(f"{name}\t{r['remote']}\t{os.path.expanduser(r.get('path') or os.path.join(root, 'repos', name))}")
PY
}

step_repos() {
  say "Repos"
  if [[ -d "$FLEET_MAC_DIR/.git" ]]; then
    note "fleet-mac: $FLEET_MAC_DIR exists"
  else
    run gh repo clone "$FLEET_MAC_REPO" "$FLEET_MAC_DIR" \
      || manual "Could not clone $FLEET_MAC_REPO (private or missing). Set FLEET_MAC_REPO to your own copy, or skip the Mac app."
  fi
  local name remote path found=0
  while IFS=$'\t' read -r name remote path; do
    found=1
    if [[ -d "$path/.git" ]]; then note "$name: $path exists"; else run git clone --filter=blob:none "$remote" "$path"; fi
  done < <(repos_from_config)
  [[ $found -eq 1 ]] || manual "No work repos yet: fill tasks.repos in config.guard.json, then rerun ./bootstrap.sh (or bin/tasks repos-sync)."
}

step_mac_app() {
  say "Mac app"
  if [[ -d "$FLEET_MAC_DIR" ]]; then
    run "$FLEET_MAC_DIR/scripts/bundle.sh"
    manual "Pin the app's approval key: $HOME/Applications/Fleet.app/Contents/MacOS/Fleet --approval-key, paste the value into board_approval_key in config.guard.json, then bin/fleet restart board."
  else
    note "fleet-mac is not cloned yet, skipped"
  fi
}

step_skills() {
  say "Skills"
  local dest="$HOME/.claude/skills" d name
  run mkdir -p "$dest"
  for d in "$FLEET"/skills/*/; do
    name="$(basename "$d")"
    if [[ -e "$dest/$name" ]]; then note "$name: already installed, left alone"; else run cp -R "$d" "$dest/$name"; fi
  done
  # Optional shared team skills (config shared_skills), linked from a work repo clone so they stay current.
  local repo names
  repo="$(config_value shared_skills.repo)"
  names="$(config_value shared_skills.names)"
  [[ -n "$repo" && -n "$names" ]] || return 0
  local shared="$FLEET/repos/$repo/skills"
  for name in $names; do  # space-separated, split on purpose
    if [[ -e "$dest/$name" ]]; then
      note "$name: already installed"
    elif [[ -d "$shared/$name" ]]; then
      run ln -s "$shared/$name" "$dest/$name"
    else
      note "$name: not found in $shared, skipped"
    fi
  done
}

step_hooks() {
  say "Leak gate"
  run git -C "$FLEET" config core.hooksPath .githooks
  if [[ -f "$HOME/.config/fleet/denylist.txt" ]]; then
    note "denylist: $HOME/.config/fleet/denylist.txt"
  else
    manual "Create the leak-check denylist: mkdir -p ~/.config/fleet && cp <your denylist> ~/.config/fleet/denylist.txt && chmod 600 ~/.config/fleet/denylist.txt (format: denylist.example.txt). Commits are blocked until it exists."
  fi
}

step_secrets() {
  say "1Password service-account token (Keychain item fleet-1password)"
  if security find-generic-password -s fleet-1password -a service-account >/dev/null 2>&1; then
    note "fleet-1password: present"
  elif [[ $DRY -eq 1 ]]; then
    note "would ask you to copy the token and save it from the clipboard"
  else
    note "Copy the fleet's 1Password service-account token to the clipboard now."
    note "It is saved from the clipboard because the Keychain prompt keeps only 128 characters."
    read -r -p "   Press Return when it is on the clipboard (or type skip) " answer
    if [[ "$answer" == "skip" ]]; then
      manual 'Save the 1Password token: security add-generic-password -U -s fleet-1password -a service-account -w "$(pbpaste)" && pbcopy </dev/null'
    else
      security add-generic-password -U -s fleet-1password -a service-account -w "$(pbpaste)"
      pbcopy </dev/null
      note "saved, clipboard cleared"
    fi
  fi
  if ! security find-generic-password -s fleet-linear >/dev/null 2>&1; then
    manual 'Optional Linear key for the watcher: security add-generic-password -a "$USER" -s fleet-linear -w'
  fi
}

step_launchd() {
  say "launchd jobs"
  if [[ ! -f "$FLEET/config.json" || ! -f "$FLEET/config.guard.json" ]]; then
    note "config is not ready, skipped"
    return
  fi
  if grep -q "YOUR_SLACK_USER_ID" "$FLEET/config.guard.json"; then
    manual "Optional: add your Slack user id with $FLEET/bootstrap.sh --onboard. Until then the watcher cannot search for posts that tag you."
  fi
  if grep -q "you@example.com" "$FLEET/config.json" "$FLEET/config.guard.json"; then
    note "config still holds example values, so jobs are not loaded yet"
    manual "After the config is filled in: cd $FLEET && bin/install-launchd"
    return
  fi
  if [[ $DRY -eq 1 ]]; then
    note "would run: $FLEET/bin/install-launchd (renders launchd/*.plist.tmpl into ~/Library/LaunchAgents and loads them)"
  else
    "$FLEET/bin/install-launchd"
  fi
  note "the nightly backup job (launchd/optional) is not installed. See scripts/backup.sh."
}

checklist() {
  say "Manual steps left"
  local i=1 t crm default_crm="mcp__claude_ai_CRM__"
  crm="$(config_value crm_connector.tool_prefix)"
  if [[ -n "$crm" && "$crm" != "$default_crm" ]]; then
    manual "Point the accounts and prep agents at your CRM connector: cd $FLEET && sed -i '' 's/$default_crm/$crm/g' .claude/agents/accounts.md .claude/agents/prep.md"
  fi
  for t in ${TODO[@]+"${TODO[@]}"}; do printf '%2d. %s\n' "$i" "$t"; i=$((i + 1)); done
  cat <<EOF
$(printf '%2d.' "$i") Sign in to Claude Code: claude, then /login. Headless connector calls need this too.
$(printf '%2d.' $((i + 1))) Connect the claude.ai connectors on your account: Slack, Superhuman, Linear, your CRM (config crm_connector), Granola, Fullstory.
$(printf '%2d.' $((i + 2))) Tailscale (optional phone access): install and sign in, then set board_extra_hosts, board_remote_bind and board_remote_clients in config.guard.json. Never use funnel.
$(printf '%2d.' $((i + 3))) Rex: start the fleet with cd $FLEET && bin/fleet up. It opens session "fleet" with windows "chief" (chat) and "chief-events" (events). Never rename them. Accept the folder trust and Remote Control prompts in each.
$(printf '%2d.' $((i + 4))) Board: open http://127.0.0.1:4317. The board writes a new token to state/board-token on each start, and the Mac app reads it there. If an action says forbidden, reload the page.
$(printf '%2d.' $((i + 5))) Seed the watcher so the first run does not flood the chief: cd $FLEET && python3 watcher/watch.py --seed
EOF
}

usage() {
  echo "usage: ./bootstrap.sh [--dry-run] [--onboard] [--answers <file>] | [--dry-run] --restore <archive>" >&2
  exit 2
}

main() {
  need_macos
  local restore_from="" onboard_only=0
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --dry-run) DRY=1 ;;
      --onboard) onboard_only=1 ;;
      --answers) [[ -f "${2:-}" ]] || { echo "bootstrap: no answers file at ${2:-}" >&2; exit 2; }; ANSWERS="$2"; shift ;;
      --restore) [[ -n "${2:-}" ]] || usage; restore_from="$2"; shift ;;
      *) usage ;;
    esac
    shift
  done
  if [[ -n "$restore_from" ]]; then
    restore "$restore_from"
    exit 0
  fi
  [[ $DRY -eq 1 ]] && echo "Dry run: nothing will change."
  if [[ $onboard_only -eq 1 ]]; then
    step_onboard
    exit 0
  fi
  step_brew
  step_clis
  step_config
  if onboarded && [[ -z "$ANSWERS" ]]; then
    say "Onboarding"
    note "done before (answers in $ONBOARDING). Rerun with ./bootstrap.sh --onboard to change them."
  else
    step_onboard
  fi
  step_venvs
  step_repos
  step_mac_app
  step_skills
  step_hooks
  step_secrets
  step_launchd
  checklist
}

main "$@"
