#!/usr/bin/env python3
"""Offline lifecycle hooks for direct turns. Persist only bounded metadata."""
from datetime import datetime
import json
import os
from pathlib import Path
import sys
import time
import uuid

import adaptive as a
import monitor
from classification import RESULTS, classify, correction, difficulty


def transcript(host, event):
    raw = event.get("transcript_path")
    if not raw:
        return None
    if host == "codex":
        root = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")) / "sessions"
    else:
        root = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude")) / "projects"
    path = Path(raw).resolve()
    if root.resolve() in path.parents and path.suffix == ".jsonl" and path.is_file():
        return path


def usage(host, event, path, offset, started):
    model, effort = event.get("model"), event.get("effort")
    totals = a.Usage()
    if path is None:
        return model, effort if effort in a.EFFORTS else None, totals.values
    missing_start = offset is None
    offset = offset or 0
    turn = event.get("turn_id")
    messages = {}
    seen = set()
    with path.open("rb") as stream:
        # A Codex turn_context can precede UserPromptSubmit. Match its exact turn ID.
        start = max(0, offset - 1048576) if host == "codex" and turn else offset
        if start:
            stream.seek(start - 1)
            if stream.read(1) != b"\n":
                stream.readline()
        for line in stream:
            try:
                entry = json.loads(line)
            except (ValueError, UnicodeError):
                continue
            if not isinstance(entry, dict):
                continue
            kind = entry.get("type")
            if host == "codex":
                payload = entry.get("payload")
                if not turn or not isinstance(payload, dict) or payload.get("turn_id") != turn:
                    continue
                if kind == "turn_context":
                    model, effort = payload.get("model", model), payload.get("effort")
                elif kind == "token_usage_record":
                    model = payload.get("model", model)
                    # The last counter is cumulative within a turn.
                    counters = payload.get("turn_token_usage") or {}
                    totals = a.Usage()
                    totals.feed({"type": "turn.completed", "usage": counters}, "codex")
                    if counters.get("total_tokens") is not None:
                        totals.values["tokens"] = a.valid_number(counters["total_tokens"], "tokens")
                    if model:
                        seen.add(model)
            elif (kind == "assistant" and entry.get("sessionId") == event["session_id"]
                  and not entry.get("isSidechain")):
                if missing_start:
                    try:
                        if datetime.fromisoformat(entry["timestamp"].replace("Z", "+00:00")).timestamp() < started:
                            continue
                    except (KeyError, ValueError, TypeError):
                        continue
                message = entry.get("message") or {}
                if not message.get("model") or message["model"].startswith("<"):
                    continue
                model, effort = message["model"], entry.get("effort")
                seen.add(model)
                if message.get("id"):
                    messages[message["id"]] = message.get("usage")
    if len(seen) > 1:
        return None, None, {}  # Do not assign a mixed turn to the final model.
    if messages and all(isinstance(item, dict) for item in messages.values()):
        totals = a.Usage()
        for item in messages.values():
            totals.feed({"type": "result", "usage": item}, "claude")
    return model, effort if effort in a.EFFORTS else None, totals.values


def handle(host, event):
    if (os.getenv("ARCH_ADVISOR_TELEMETRY") == "0" or os.getenv("ARCH_ADVISOR_NESTED") == "1"
            or event.get("agent_id") or not event.get("session_id") or not event.get("cwd")):
        return
    kind = event["hook_event_name"]
    workspace = Path(event["cwd"])
    scope = a.scope_id(workspace, host)
    session = a.digest([scope, event["session_id"]])
    turn = a.digest([session, event["turn_id"]]) if event.get("turn_id") else None
    path = transcript(host, event)
    now = time.time()
    outcome = None
    with a.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM active_turns WHERE session=?", (session,)).fetchone()
        def log(name, metadata=None):
            monitor.log(db, scope, host, name, now, metadata)
        if kind == "UserPromptSubmit":
            if row and turn and row["run"] == turn:
                return
            raw = event.get("prompt") or ""
            prompt = raw[:512].strip().casefold()
            outcome = RESULTS.get(prompt.rstrip("!. ")) if len(raw) < 512 else None
            previous = row and row["finished"] and 0 <= now - row["finished"] <= 86400
            if outcome:
                if not previous:
                    return
                task = row["task"]
                db.execute("DELETE FROM active_turns WHERE session=?", (session,))
                if not db.execute("INSERT OR IGNORE INTO outcomes VALUES (?,?,?,?,?)",
                                  (scope, task, outcome, "user:direct", now)).rowcount:
                    return
                log("feedback", row)
            else:
                run = turn or uuid.uuid4().hex
                if previous and correction(prompt):
                    task, role, context, level = (row[k] for k in ("task", "role", "context", "difficulty"))
                    log("correction", row)
                else:
                    task = run
                    role, context = classify(prompt)
                    level = difficulty(prompt, role)
                if row and not row["finished"]:
                    log("superseded", row)
                db.execute("DELETE FROM active_turns WHERE started < ?", (now - 86400,))
                db.execute("INSERT OR REPLACE INTO active_turns VALUES (?,?,?,?,?,?,?,?,NULL)",
                           (session, run, task, now, path.stat().st_size if path else None, role, context, level))
                log("submitted", dict(role=role, context=context, difficulty=level, task=task))
                return
        elif kind in ("Stop", "StopFailure", "Interrupt"):
            if not row or row["finished"] or (turn and row["run"] != turn):
                if not row:
                    log("unmatched_stop")
                return
            task = row["task"]
            log("stop", row)
            if kind != "Stop" or not 0 <= now - row["started"] <= 86400:
                log({"Interrupt":"interrupted", "StopFailure":"technical_failure"}.get(kind, "expired"), row)
                db.execute("DELETE FROM active_turns WHERE session=?", (session,))
                return
            model, effort, metrics = usage(host, event, path, row["offset"], row["started"])
            if not model:
                log("mixed_models" if not metrics else "missing_model", row)
                db.execute("DELETE FROM active_turns WHERE session=?", (session,))
                return
            a.record(workspace, host, dict(id=row["run"], task_id=task, role=row["role"], context=row["context"],
                     provider=host, model=model, effort=effort, duration_seconds=now-row["started"],
                     difficulty=row["difficulty"], classifier="explicit" if os.getenv("ARCH_ADVISOR_DIFFICULTY")
                     in a.DIFFICULTIES else "rules-v1", usage_source="hook", exit_code=0, **metrics), connection=db)
            db.execute("UPDATE active_turns SET finished=? WHERE session=?", (now, session))
            log("recorded", row)
        else:
            return
    if outcome:
        summary = a.feedback_summary(workspace, host, task, a.build_parser(host), local=True)
        decision = summary["recommendation"]
        if decision["action"] == "recommend_change":
            return notice(decision, "Verified results suggest", decision["proposal_id"])
        if decision["action"] == "evaluate_alternative":
            return f"Arch Advisor · {row['role']}/{row['context']} · performance declined. Compare another setting."
    else:
        with a.connect() as db:
            rows, _ = a.tasks(db, scope, 30, row["role"], row["context"])
        timing = a.timing_review(rows)
        if timing.get("to") and timing["samples"] % 10 == 0:
            return notice(timing, "Faster in observed turns. Check quality before switching", "timing only")


def notice(decision, description, detail):
    def label(choice):
        return f"{choice['model']} ({choice['effort'] or '?'})"
    return (f"Arch Advisor · {decision['role']}/{decision['context']} · {description} · "
            f"{label(decision['from'])} → {label(decision['to'])} · {detail}")


if __name__ == "__main__":
    try:
        event = json.load(sys.stdin)
        message = handle(sys.argv[1], event)
        if message:
            print(json.dumps({"systemMessage": message}))
    except Exception:
        try:
            if os.getenv("ARCH_ADVISOR_TELEMETRY") != "0" and os.getenv("ARCH_ADVISOR_NESTED") != "1":
                with a.connect() as db:
                    monitor.log(db, a.scope_id(event["cwd"], sys.argv[1]), sys.argv[1], "observer_error", time.time())
        except Exception:
            pass
        # Observability must never block the user or expose event contents.
        print(json.dumps({"systemMessage": "Arch Advisor: local measurement unavailable."}))
