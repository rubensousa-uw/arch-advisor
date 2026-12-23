#!/usr/bin/env python3
"""Read the settings and token totals of a local Codex thread, so a correction can resume it."""
import argparse
import json
import os
from pathlib import Path
import re
import shlex
import sys

FIELDS = ("input_tokens", "output_tokens", "cached_input_tokens", "cache_write_input_tokens")


class ThreadError(ValueError):
    pass


def read(thread_id):
    if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", thread_id or ""):
        raise ThreadError("Invalid Codex thread ID")
    root = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")) / "sessions"
    files = sorted(root.glob(f"*/*/*/rollout-*-{thread_id}.jsonl"))
    if not files:
        raise ThreadError("No local Codex thread with this ID. Start a new run instead.")
    settings, totals = None, None
    with files[-1].open(encoding="utf-8", errors="replace") as stream:
        for line in stream:
            # Skip message bodies without decoding them.
            if '"turn_context"' not in line and '"thread_token_usage"' not in line:
                continue
            try:
                event = json.loads(line)
                payload = event["payload"]
                if event["type"] == "turn_context":
                    settings = {"model": payload["model"], "effort": payload.get("effort"), "cwd": payload["cwd"]}
                elif event["type"] == "token_usage_record":
                    totals = {key: payload["thread_token_usage"].get(key) for key in FIELDS}
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
    if not settings:
        raise ThreadError("This Codex thread has no readable settings. Start a new run instead.")
    return {**settings, "totals": totals}


def settings(thread_id, workspace, effort=None):
    """Return (model, effort) of the thread. A change of either would discard its cache."""
    thread = read(thread_id)
    if Path(thread["cwd"]).resolve() != Path(workspace).resolve():
        raise ThreadError("This Codex thread belongs to another workspace")
    if effort and effort != thread["effort"]:
        raise ThreadError(f"This Codex thread runs at effort {thread['effort'] or 'default'}. "
                          "Omit the effort to resume it, or start a new run.")
    return thread["model"], thread["effort"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("thread")
    parser.add_argument("--cd", required=True)
    parser.add_argument("--effort")
    args = parser.parse_args()
    try:
        model, level = settings(args.thread, args.cd, args.effort)
    except (ThreadError, OSError) as error:
        print(f"arch-advisor: {error}", file=sys.stderr)
        sys.exit(4)
    print(f"LANE_MODEL={shlex.quote(model)}\nEFFORT={shlex.quote(level or '')}")
