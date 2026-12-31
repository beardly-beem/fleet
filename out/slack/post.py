#!/usr/bin/env python3
"""Old name for bin/slack-post, kept so earlier instructions and cards still work (the user, 2026-12-03).

All checks and the post itself live in bin/slack-post, which the fleet cannot edit.
Usage: post.py <channel_id> <text file> [--thread <ts>]
"""
import os
import sys
from pathlib import Path

POST = Path(__file__).resolve().parents[2] / "bin" / "slack-post"
os.execv(sys.executable, [sys.executable, str(POST), *sys.argv[1:]])
