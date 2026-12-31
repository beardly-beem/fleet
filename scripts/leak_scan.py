#!/usr/bin/env python3
"""Scan files or git history for customer names and secret-like patterns.

Three checks:
  denylist  terms from a local file that is never committed
            (default ~/.config/fleet/denylist.txt, override with LEAKCHECK_DENYLIST)
  owner     the template owner's name, from the repo's local git config fleet.ownerName
            (or LEAKCHECK_OWNER_NAME), in --staged and --tree only, LICENSE excepted.
            Unset in a personal fleet folder, so it checks only the template repos.
  patterns  generic shapes that should never be in this repo: emails outside
            placeholder domains, Slack ids, tokens, Zoom links and IP addresses

Targets:
  --staged         the staged version of every staged file (pre-commit)
  --tree [DIR]     every tracked or untracked, not ignored file in the repo at DIR
  --history [DIR]  every commit message and patch on every ref

Exit 0 when clean, 1 on any hit, 2 on a usage or setup error.
"""
import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

DEFAULT_DENYLIST = Path.home() / ".config" / "fleet" / "denylist.txt"
ALLOW_FILE = ".leakcheck-allow"

PATTERNS = {
    "email": re.compile(r"\b[A-Za-z0-9._%+-]+@((?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,})\b"),
    "slack-id": re.compile(r"\b[CDGUW]0[A-Z0-9]{7,11}\b"),
    "slack-token": re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{8,}"),
    "github-token": re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"),
    "api-key": re.compile(r"\b(?:sk-[A-Za-z0-9_-]{20,}|sm_[A-Za-z0-9_-]{16,}|ops_[A-Za-z0-9_-]{20,}|lin_api_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})"),
    "private-key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "zoom-link": re.compile(r"zoom\.us/(?:j|my)/", re.I),
    "ip-address": re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])"),
}
SAFE_EMAIL_DOMAINS = re.compile(r"(?:^|\.)(?:example\.(?:com|org|net)|anthropic\.com|users\.noreply\.github\.com)$", re.I)
SAFE_IPS = {"127.0.0.1", "0.0.0.0", "255.255.255.255"}
TEST_NETS = ("192.0.2.", "198.51.100.", "203.0.113.")  # RFC 5737 documentation ranges
FILE_SUFFIX = re.compile(r"\.(?:png|jpe?g|gif|svg|icns|pdf|json|txt)$", re.I)
FAKE_SLACK_ID = re.compile(r"^[CDGUW]0+\d?$|EXAMPLE")
SKIP_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".icns", ".ico", ".pdf", ".zip", ".gz", ".car"}


def load_denylist(path):
    """Return a list of (label, compiled regex) from the denylist file."""
    rules = []
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("re:"):
            rules.append((line, re.compile(line[3:], re.I)))
        else:
            rules.append((line, re.compile(r"(?<![A-Za-z0-9])" + re.escape(line) + r"(?![A-Za-z0-9])", re.I)))
    return rules


def owner_rules(root):
    """A rule for each spelling of the template owner's name the refresh would take out."""
    name = os.environ.get("LEAKCHECK_OWNER_NAME") or subprocess.run(
        ["git", "-C", str(root), "config", "--get", "fleet.ownerName"], capture_output=True, text=True).stdout.strip()
    if not name:
        return []
    parts = name.split()
    first = re.escape(parts[0])
    spellings = [rf"{first}s?(?![a-z])", rf"(?<![A-Za-z]){first.lower()}s?(?![a-z])", rf"(?<![A-Z]){first.upper()}(?![A-Z])"]
    if len(parts) > 1:
        spellings.append(r"(?<![A-Za-z0-9])" + re.escape("".join(parts).lower()) + r"(?![A-Za-z0-9])")
    return [("owner name (git config fleet.ownerName)", re.compile("|".join(spellings)))]


def load_allow(root):
    """Exact strings listed in .leakcheck-allow are not reported by the pattern check."""
    path = Path(root) / ALLOW_FILE
    if not path.exists():
        return set()
    return {l.strip() for l in path.read_text().splitlines() if l.strip() and not l.startswith("#")}


def pattern_hits(text, allow):
    for name, rx in PATTERNS.items():
        for m in rx.finditer(text):
            value = m.group(0)
            if value in allow:
                continue
            if name == "email" and (SAFE_EMAIL_DOMAINS.search(m.group(1)) or FILE_SUFFIX.search(m.group(1))):
                continue
            if name == "slack-id" and FAKE_SLACK_ID.search(value):
                continue
            if name == "ip-address" and (value in SAFE_IPS or value.startswith(TEST_NETS)
                                         or not all(int(p) < 256 for p in value.split("."))):
                continue
            yield name, value


def denylist_hits(text, rules):
    for label, rx in rules:
        m = rx.search(text)
        if m:
            yield "denylist", f"{label} ({m.group(0)!r})"


def scan_text(where, text, rules, allow, report):
    for lineno, line in enumerate(text.splitlines(), 1):
        for kind, value in list(denylist_hits(line, rules)) + list(pattern_hits(line, allow)):
            report.append(f"{where}:{lineno}: {kind}: {value}")


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=True).stdout


def staged_items(root):
    names = git(root, "diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z").decode().split("\0")
    for name in filter(None, names):
        yield name, git(root, "show", f":{name}")


def tree_items(root):
    names = git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard").decode().split("\0")
    for name in filter(None, names):
        path = Path(root) / name
        if path.is_file():
            yield name, path.read_bytes()


def history_items(root):
    if not git(root, "rev-list", "--all").strip():
        return
    yield "git-log", git(root, "log", "--all", "-p", "--format=commit %H%n%B", "--no-color")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    target = ap.add_mutually_exclusive_group(required=True)
    target.add_argument("--staged", action="store_true")
    target.add_argument("--tree", nargs="?", const=".", metavar="DIR")
    target.add_argument("--history", nargs="?", const=".", metavar="DIR")
    ap.add_argument("--no-denylist", action="store_true", help="patterns only (CI cannot see the local denylist)")
    args = ap.parse_args()

    root = Path(args.tree or args.history or ".").resolve()
    rules = []
    if not args.no_denylist:
        deny = Path(os.environ.get("LEAKCHECK_DENYLIST", DEFAULT_DENYLIST)).expanduser()
        if not deny.exists():
            print(f"leak-check: no denylist at {deny}. Copy denylist.example.txt there and fill in real names.", file=sys.stderr)
            return 2
        rules = load_denylist(deny)
    owner = [] if args.history else owner_rules(root)
    allow = load_allow(root)

    items = staged_items(root) if args.staged else tree_items(root) if args.tree else history_items(root)
    report = []
    for name, blob in items:
        file_rules = rules if name == "LICENSE" else rules + owner
        scan_text(f"{name} (path)", name, file_rules, allow, report)
        if Path(name).suffix.lower() not in SKIP_SUFFIXES and b"\0" not in blob[:8000]:
            scan_text(name, blob.decode("utf-8", "replace"), file_rules, allow, report)

    for line in report:
        print(line)
    print(f"leak-check: {len(report)} hit(s)", file=sys.stderr)
    return 1 if report else 0


if __name__ == "__main__":
    sys.exit(main())
