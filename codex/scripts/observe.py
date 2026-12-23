#!/usr/bin/env python3
"""Lifecycle hooks for direct turns. Persist only bounded metadata."""
import json
import os
from pathlib import Path
import sys
import time
import uuid

import adaptive as a
import autoselect
import catalog
import monitor
import routing
from classification import classify, difficulty, followup, refine
from evidence import inspect_turn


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


def handle(host, event):
    if (os.getenv("ARCH_ADVISOR_NESTED") == "1" or event.get("agent_id")
            or not event.get("session_id") or not event.get("cwd")):
        return
    kind = event["hook_event_name"]
    # Model updates need no measurement, so they keep working with collection turned off.
    measured = os.getenv("ARCH_ADVISOR_TELEMETRY") != "0"
    message = measure(host, event, kind) if measured else None
    if kind not in ("UserPromptSubmit", "Stop") or os.getenv("ARCH_ADVISOR_REFRESH") == "0":
        return message
    try:
        catalog.schedule()
        if not message:
            cache = catalog.read()
            autoselect.first_run(cache)
            note = autoselect.unseen(cache)
            if note or not measured:
                return note
            context = os.getenv("ARCH_ADVISOR_TASK_CLASS", "general")
            workspace = Path(event["cwd"])
            session = a.digest([a.scope_id(workspace, host), event["session_id"]])
            report = a.evaluations(workspace, host, a.valid_text(context, "task class"), notify=session)
            if report.get("notices"):
                parts = [benchmark_notice(item) for item in report["notices"]]
                return ("Arch Advisor · Evaluate only · AA reference, local gains unknown · " + " · ".join(parts)
                        + " · adaptive report / accept ID / reject ID")
    except Exception:
        pass  # A refresh failure must never interfere with turn measurement.
    return message


def benchmark_notice(item):
    def label(option):
        return f'{option["model"]}/{option["effort"] or "inherit"}' if option else "unknown"
    ref = item["reference"]
    target = ref["after"]
    route = "" if item["route_supported"] else " manual"
    change = " (baseline AA unknown)"
    if ref["before"]:
        saving = ref["saving_usd_per_task"]
        price = f'${abs(saving):.4f} {"more" if saving < 0 else "saved"}' if saving else "same price"
        change = f' ({ref["intelligence_delta"]:+g} points, {price})'
    return (f'{item["role"]}/{item["context"]}{route} {label(item["from"])} → {label(item["to"])} '
            f'AA {target["intelligence"]:g} ${target["cost_per_task_usd"]:.4f}/task{change} '
            f'verified n={item["baseline"]["verified"]}/{item["candidate"]["verified"]} [{item["id"]}]')


def measure(host, event, kind):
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
            if turn and ((row and row["run"] == turn) or db.execute(
                    "SELECT 1 FROM runs WHERE id=? UNION ALL SELECT 1 FROM feedback_turns WHERE run=?",
                    (turn, turn)).fetchone()):
                return
            verdict, prompt, retry = followup(event.get("prompt") or "")
            previous = row and row["finished"] is not None and 0 <= now - row["finished"] <= 86400
            offset = path.stat().st_size if path else None
            if verdict:
                if turn:
                    db.execute("INSERT INTO feedback_turns VALUES (?)", (turn,))
                # Keep the completed task available for an explicit correction.
                # A direct verdict can revise a prior direct verdict, never a manual check.
                if previous and db.execute("""INSERT INTO outcomes VALUES (?,?,?,?,?)
                                  ON CONFLICT(scope, task_id) DO UPDATE SET
                                  outcome=excluded.outcome,updated=excluded.updated
                                  WHERE outcomes.evidence='user:direct' AND outcomes.outcome!=excluded.outcome""",
                                  (scope, row["task"], verdict, "user:direct", now)).rowcount:
                    outcome = verdict
                    task = row["task"]
                    log("feedback", row)
            if prompt or not verdict:
                if not turn and row and row["finished"] is None and 0 <= now - row["started"] <= 86400:
                    # Claude may redeliver a correction after the transcript advances.
                    if (retry and row["task"] != row["run"]) or (offset is not None and row["offset"] == offset):
                        return
                run = turn or uuid.uuid4().hex
                if previous and retry:
                    next_task, role, context, level = (row[k] for k in ("task", "role", "context", "difficulty"))
                    log("correction", row)
                else:
                    next_task = run
                    role, context = classify(prompt)
                    level = difficulty(prompt, role)
                if row and row["finished"] is None:
                    log("superseded", row)
                db.execute("DELETE FROM active_turns WHERE COALESCE(finished, started) < ?", (now - 86400,))
                db.execute("INSERT OR REPLACE INTO active_turns VALUES (?,?,?,?,?,?,?,?,NULL)",
                           (session, run, next_task, now, offset, role, context, level))
                log("submitted", dict(role=role, context=context, difficulty=level, task=next_task))
            if not outcome:
                return
        elif kind in ("Stop", "StopFailure", "Interrupt"):
            if not row or row["finished"] or (turn and row["run"] != turn):
                if not row:
                    log("unmatched_stop")
                return
            task = row["task"]
            log("stop", row)
            if not 0 <= now - row["started"] <= 86400:
                log("expired", row)
                db.execute("DELETE FROM active_turns WHERE session=?", (session,))
                return
            model, effort, metrics, signals = inspect_turn(host, event, path, row["offset"], row["started"])
            if kind != "Stop" and (not model or not any(value is not None for value in metrics.values())):
                log("interrupted" if kind == "Interrupt" else "technical_failure", row)
                db.execute("DELETE FROM active_turns WHERE session=?", (session,))
                return
            if not model:
                log("mixed_models" if not metrics else "missing_model", row)
                db.execute("DELETE FROM active_turns WHERE session=?", (session,))
                return
            role, context, level = row["role"], row["context"], row["difficulty"]
            basis = "retry"
            if task == row["run"]:
                role, context, level, basis = refine(role, context, level, signals.counts)
            a.record(workspace, host, dict(id=row["run"], task_id=task, role=role, context=context,
                     provider=host, model=model, effort=effort, duration_seconds=now-row["started"],
                     difficulty=level, classifier="explicit" if os.getenv("ARCH_ADVISOR_DIFFICULTY")
                     in a.DIFFICULTIES else "rules-v2", usage_source="hook",
                     exit_code={"Stop": 0, "Interrupt": 130, "StopFailure": 1}[kind], **metrics), connection=db,
                     observation=(signals.status() if kind == "Stop" else "inconclusive", basis, signals.counts))
            db.execute("UPDATE active_turns SET finished=?,role=?,context=?,difficulty=? WHERE session=?",
                       (now, role, context, level, session))
            row = db.execute("SELECT * FROM active_turns WHERE session=?", (session,)).fetchone()
            log("recorded", row)
            if kind != "Stop":
                db.execute("DELETE FROM active_turns WHERE session=?", (session,))
                return
        else:
            return
    if outcome:
        summary = a.feedback_summary(workspace, host, task, a.build_parser(host), local=True)
        decision = summary["recommendation"]
        if decision["action"] == "recommend_change":
            with a.connect() as db:
                if not db.execute("INSERT OR IGNORE INTO notices VALUES (?)", (decision["proposal_id"],)).rowcount:
                    return
            savings = decision["per_accepted"].get("duration_seconds")
            detail = f'{savings["saved"]:+.1f}s saved per acceptance' if savings else "time unknown"
            tokens = decision["per_accepted"].get("tokens")
            if tokens:
                difference = tokens["saved"]
                detail += f' · {abs(difference):.1f} tokens {"more" if difference < 0 else "saved"} per acceptance'
            detail += (f' · quality lower bound {decision["quality_bound"]:+.1%} · '
                       f'n={decision["baseline_tasks"]}/{decision["candidate_tasks"]} · {decision["proposal_id"]}')
            return notice(decision, "Verified results suggest", detail)
        if decision["action"] == "evaluate_alternative":
            return f"Arch Advisor · {row['role']}/{row['context']} · performance declined. Compare another setting."
    else:
        with a.connect() as db:
            rows, _ = a.tasks(db, scope, 30, row["role"], row["context"])
            settings = a.preferences(db, scope)
            if signals.status() != "inconclusive":
                peers = monitor.peer_scopes(db, host, scope, now-30*86400)
                projects = [rows] + [a.tasks(db, peer, 30, row["role"], row["context"])[0] for peer in peers]
                for item in a.advisory(rows, projects, settings):
                    samples = item["baseline_tasks"] + item["candidate_tasks"]
                    if (item["difficulty"] == row["difficulty"] and item["action"] == "evaluate_only"
                            and samples % 10 == 0):
                        item.update(role=row["role"], context=row["context"])
                        return notice(item, "Test evidence suggests evaluation only",
                                      f'{samples} tasks, {item["projects"]} project(s)')
        timing = a.timing_review(rows, settings)
        if timing.get("to") and timing["samples"] % 10 == 0:
            return notice(timing, "Faster in observed turns. Check quality before switching", "timing only")


def notice(decision, description, detail):
    def label(choice):
        return f"{choice['model']} ({choice['effort'] or '?'})"
    return (f"Arch Advisor · {decision['role']}/{decision['context']} · {description} · "
            f"{label(decision['from'])} → {label(decision['to'])} · {detail}")


if __name__ == "__main__":
    output = {}
    try:
        event = json.load(sys.stdin)
        try:
            hint = routing.hint(sys.argv[1], event)
            if hint:
                output["hookSpecificOutput"] = {"hookEventName": "UserPromptSubmit", "additionalContext": hint}
        except Exception:
            pass  # Routing is advice; measurement continues without it.
        message = handle(sys.argv[1], event)
        if message:
            output["systemMessage"] = message
    except Exception:
        try:
            if os.getenv("ARCH_ADVISOR_TELEMETRY") != "0" and os.getenv("ARCH_ADVISOR_NESTED") != "1":
                with a.connect() as db:
                    monitor.log(db, a.scope_id(event["cwd"], sys.argv[1]), sys.argv[1], "observer_error", time.time())
        except Exception:
            pass
        # Observability must never block the user or expose event contents.
        output["systemMessage"] = "Arch Advisor: local measurement unavailable."
    if output:
        print(json.dumps(output))
