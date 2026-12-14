#!/usr/bin/env python3
"""Offline lifecycle hooks for direct turns. Persist only bounded metadata."""
import json
import os
from pathlib import Path
import re
import sys
import time
import uuid

import adaptive as a


# Never derive database identifiers from free-form text.
CATEGORIES = (
    ("second-opinion", "review", r"segunda opini[aã]o|second opinion|review|rev[êe]|revis[aã]o"),
    ("verification", "tests", r"testa|testar|verify|verifica|run (?:the )?tests|valida|check"),
    ("complex", "design", r"architecture|arquite[ct]t?ura|design|refactor|refatora|investiga|debug|diagnostica"),
    ("routine", "implementation", r"fix|corrige|implementa|implement|adiciona|add|altera|update|atualiza|cria|create"),
    ("session", "analysis", r"an[aá]lise|analisa|analy[sz]e|explain|explica|compara|compare"),
)
RESULTS = {"funcionou": "accepted", "resolvido": "accepted", "it worked": "accepted",
           "accepted": "accepted", "✅": "accepted", "não funcionou": "rejected",
           "não resolveu": "rejected", "didn't work": "rejected", "rejected": "rejected", "❌": "rejected"}


def classify(prompt):
    text = re.sub(r"^(?:(?:por favor|please|faz|uma?|podes|can you)\s+)+", "", prompt)
    suffix = next(("-" + tag for tag in ("python", "typescript", "javascript", "sql", "rust", "swift")
                   if re.search(r"\b" + tag + r"\b", text)), "")
    for role, name, pattern in CATEGORIES:
        if re.match(r"(?:" + pattern + r")\b", text):
            return role, "direct-" + name + suffix
    return "session", "direct-general" + suffix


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


def usage(host, event, path, offset):
    model, effort, tokens = event.get("model"), None, None
    if path is None or (host == "claude" and offset is None):
        return model, effort, tokens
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
                    tokens = (payload.get("turn_token_usage") or {}).get("total_tokens")
                    if model:
                        seen.add(model)
            elif (kind == "assistant" and entry.get("sessionId") == event["session_id"]
                  and not entry.get("isSidechain")):
                message = entry.get("message") or {}
                if not message.get("model") or message["model"].startswith("<"):
                    continue
                model, effort = message["model"], entry.get("effort")
                seen.add(model)
                if message.get("id"):
                    messages[message["id"]] = message.get("usage")
    if len(seen) > 1:
        return None, None, None  # Do not assign a mixed turn to the final model.
    if messages and all(isinstance(item, dict) for item in messages.values()):
        totals = a.Usage()
        for item in messages.values():
            totals.feed({"type": "result", "usage": item}, "claude")
        tokens = totals.values["tokens"]
    return model, effort if effort in a.EFFORTS else None, tokens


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
        db.execute("""CREATE TABLE IF NOT EXISTS turns (session TEXT PRIMARY KEY, task TEXT,
                   started REAL, offset INTEGER, role TEXT, context TEXT, finished REAL)""")
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM turns WHERE session=?", (session,)).fetchone()
        if kind == "UserPromptSubmit":
            if row and turn and row["task"] == turn:
                return
            raw = event.get("prompt") or ""
            prompt = raw[:512].strip().casefold()
            outcome = RESULTS.get(prompt.rstrip("!. ")) if len(raw) < 512 else None
            if outcome:
                if not row or not row["finished"] or now - row["finished"] > 86400:
                    return
                task = row["task"]
                db.execute("DELETE FROM turns WHERE session=?", (session,))
                # Explicit manual verification already recorded takes precedence.
                if not db.execute("INSERT OR IGNORE INTO outcomes VALUES (?,?,?,?,?)",
                                  (scope, task, outcome, "user:direct", now)).rowcount:
                    return
            else:
                role, context = classify(prompt)
                db.execute("DELETE FROM turns WHERE started < ?", (now - 86400,))
                db.execute("INSERT OR REPLACE INTO turns VALUES (?,?,?,?,?,?,NULL)",
                           (session, turn or uuid.uuid4().hex, now, path.stat().st_size if path else None, role, context))
                return
        elif kind in ("Stop", "StopFailure", "Interrupt"):
            if not row or row["finished"] or (turn and row["task"] != turn):
                return
            task = row["task"]
            if kind != "Stop" or not 0 <= now - row["started"] <= 86400:
                db.execute("DELETE FROM turns WHERE session=?", (session,))
                return
            model, effort, tokens = usage(host, event, path, row["offset"])
            if not model:
                db.execute("DELETE FROM turns WHERE session=?", (session,))
                return
            a.record(workspace, host, dict(id=task, task_id=task, role=row["role"], context=row["context"],
                     provider=host, model=model, effort=effort, tokens=tokens, duration_seconds=now-row["started"],
                     usage_source="hook", exit_code=0), connection=db)
            db.execute("UPDATE turns SET finished=? WHERE session=?", (now, session))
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
        message = handle(sys.argv[1], json.load(sys.stdin))
        if message:
            print(json.dumps({"systemMessage": message}))
    except Exception:
        # Observability must never block the user or expose event contents.
        print(json.dumps({"systemMessage": "Arch Advisor: local measurement unavailable."}))
