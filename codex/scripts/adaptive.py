#!/usr/bin/env python3
"""Local task evidence, personal Pareto frontiers and reviewable project changes."""
import argparse
from collections import defaultdict
from contextlib import contextmanager, nullcontext
import hashlib
import json
import math
import os
from pathlib import Path
import random
import re
import signal
import sqlite3
from statistics import NormalDist, mean
import subprocess
import sys
import time
import uuid

import monitor
import autoselect
import catalog
import claude_config
from catalog import EFFORTS, atomic_write, state_dir
import comparisons
import limits
import threads
from evidence import SIGNALS, STATUSES
from classification import DIFFICULTIES, difficulty as infer_difficulty

ROLES = ("session", "routine", "complex", "second-opinion", "verification")
PROVIDERS = ("claude", "codex", "opencode")
METRICS = ("duration_seconds", "tokens", "api_cost_usd", "quota_units")
BREAKDOWN = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")


class AdaptiveError(Exception):
    pass


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def workspace_id(workspace):
    return digest(str(Path(workspace).resolve()))


@contextmanager
def connect():
    directory = state_dir()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / "history.sqlite3"
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    os.close(fd)
    os.chmod(path, 0o600)
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    db.executescript(monitor.SCHEMA + """
        CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, scope TEXT NOT NULL,
          task_id TEXT NOT NULL, created REAL NOT NULL, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS feedback_turns (run TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS outcomes (scope TEXT NOT NULL, task_id TEXT NOT NULL,
          outcome TEXT NOT NULL, evidence TEXT NOT NULL, updated REAL NOT NULL,
          PRIMARY KEY(scope, task_id));
        CREATE TABLE IF NOT EXISTS proposals (id TEXT PRIMARY KEY, scope TEXT NOT NULL,
          status TEXT NOT NULL, payload TEXT NOT NULL, updated REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS notices (id TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS policies (scope TEXT PRIMARY KEY, enabled INTEGER NOT NULL);
        CREATE INDEX IF NOT EXISTS runs_scope ON runs(scope, created);
    """)
    try:
        with db:
            yield db
    finally:
        db.close()


def scope_id(workspace, host):
    return digest([workspace_id(workspace), host])


def valid_text(value, label, limit=200):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@+\-]{0," + str(limit - 1) + "}", value):
        raise AdaptiveError(f"Invalid {label}; use a short identifier, not free text")
    return value


def valid_number(value, label):
    if value is not None and (type(value) not in (int, float) or not math.isfinite(value) or value < 0):
        raise AdaptiveError(f"Invalid {label}; expected a nonnegative finite number or null")
    return value


def record(workspace, host, value, *, connection=None, observation=None):
    allowed = {"id", "task_id", "role", "context", "provider", "model", "effort", "exit_code",
               "duration_seconds", "tokens", "api_cost_usd", "quota_units", "quota_key", "usage_source", "difficulty", "classifier", *BREAKDOWN}
    if not isinstance(value, dict) or set(value) - allowed:
        raise AdaptiveError("Record contains unknown fields; prompts, responses and code are not accepted")
    row = dict(value)
    if observation is not None:
        status, basis, signals = observation
        if (status not in STATUSES or basis not in ("prompt", "retry", "ambiguous", "edits", "tests", "reads", "reviews")
                or set(signals) != set(SIGNALS) or any(type(n) is not int or n < 0 for n in signals.values())):
            raise AdaptiveError("Invalid execution evidence")
        row.update(technical_status=status, intent_source=basis, signals=signals)
    if host not in ("claude", "codex") or row.get("role") not in ROLES or row.get("provider") not in PROVIDERS:
        raise AdaptiveError("Invalid host, role or provider")
    row["id"] = valid_text(row.get("id", uuid.uuid4().hex), "run ID")
    row["task_id"] = valid_text(row.get("task_id") or uuid.uuid4().hex, "task ID")
    row["context"] = valid_text(row.get("context", "general"), "task class")
    valid_text(row.get("model"), "model ID")
    if row.get("effort") not in (None, *EFFORTS):
        raise AdaptiveError("Invalid effort")
    if type(row.get("exit_code")) is not int or not 0 <= row["exit_code"] <= 255:
        raise AdaptiveError("Invalid exit code")
    row.setdefault("difficulty", "unknown" if row.get("usage_source") == "hook" else "standard")
    row.setdefault("classifier", "explicit")
    if row["difficulty"] not in DIFFICULTIES or row["classifier"] not in ("explicit", "rules-v1", "rules-v2", "role"):
        raise AdaptiveError("Invalid difficulty or classifier")
    for key in (*METRICS, *BREAKDOWN):
        row[key] = valid_number(row.get(key), key)
    if row["duration_seconds"] is None:
        raise AdaptiveError("duration_seconds is required")
    if row["quota_units"] is not None:
        valid_text(row.get("quota_key"), "quota unit/provider/plan key")
    else:
        row["quota_key"] = None
    row["usage_source"] = valid_text(row.get("usage_source", "manual"), "usage source")
    scope = scope_id(workspace, host)
    with (nullcontext(connection) if connection is not None else connect()) as db:
        previous = db.execute("SELECT payload FROM runs WHERE scope=? AND task_id=? LIMIT 1", (scope, row["task_id"])).fetchone()
        if previous:
            first = json.loads(previous[0])
            if first["context"] != row["context"]:
                raise AdaptiveError("Retries must retain the task class; use a new task ID for another task")
        try:
            db.execute("INSERT INTO runs VALUES (?,?,?,?,?)", (row["id"], scope, row["task_id"], time.time(), json.dumps(row)))
        except sqlite3.IntegrityError:
            raise AdaptiveError("Run ID already recorded; duplicate imports are refused") from None
        # A directly observed retry cannot erase an explicit verification.
        if observation is None:
            db.execute("DELETE FROM outcomes WHERE scope=? AND task_id=?", (scope, row["task_id"]))
    return row


def feedback(workspace, host, task_id, outcome, evidence):
    scope = scope_id(workspace, host)
    valid_text(task_id, "task ID")
    valid_text(evidence, "evidence reference")
    if outcome not in ("accepted", "rejected", "unknown"):
        raise AdaptiveError("Outcome must be accepted, rejected or unknown")
    with connect() as db:
        if not db.execute("SELECT 1 FROM runs WHERE scope=? AND task_id=?", (scope, task_id)).fetchone():
            raise AdaptiveError("Unknown task in this project/host")
        db.execute("INSERT OR REPLACE INTO outcomes VALUES (?,?,?,?,?)", (scope, task_id, outcome, evidence, time.time()))


class Usage:
    """Retain only numeric usage fields; discard all other provider output."""
    def __init__(self, resumed=None):
        self.values = dict.fromkeys(("tokens", "api_cost_usd", "quota_units", "quota_key", *BREAKDOWN))
        self.incomplete = set()
        # Codex reports totals for the whole thread, so a resumed run subtracts what came before.
        self.before = {}
        if resumed:
            try:
                self.before = threads.read(resumed)["totals"] or dict.fromkeys(threads.FIELDS)
            except (threads.ThreadError, OSError):
                self.before = dict.fromkeys(threads.FIELDS)

    def feed(self, line, provider):
        try:
            event = json.loads(line) if isinstance(line, str) else line
            if not isinstance(event, dict):
                return
            usage = event.get("usage")
            if provider == "codex" and event.get("type") == "turn.completed" and isinstance(usage, dict):
                if self.before:
                    usage = {key: usage[key] - self.before[key] if all(
                        type(source.get(key)) is int for source in (usage, self.before)) else None for key in threads.FIELDS}
                # Codex includes cached input in input_tokens.
                self.add("input_tokens", usage.get("input_tokens"))
                self.add("output_tokens", usage.get("output_tokens"))
                self.add("cache_read_tokens", usage.get("cached_input_tokens"))
                self.add("cache_write_tokens", usage.get("cache_write_input_tokens"))
                self.add("tokens", usage.get("input_tokens"), usage.get("output_tokens"))
            elif provider == "claude" and event.get("type") == "result" and isinstance(usage, dict):
                self.add("input_tokens", usage.get("input_tokens"))
                self.add("output_tokens", usage.get("output_tokens"))
                self.add("cache_read_tokens", usage.get("cache_read_input_tokens"))
                self.add("cache_write_tokens", usage.get("cache_creation_input_tokens"))
                self.add("tokens", usage.get("input_tokens"), usage.get("output_tokens"),
                         usage.get("cache_read_input_tokens"), usage.get("cache_creation_input_tokens"))
                self.add("api_cost_usd", event.get("total_cost_usd"))
            elif provider == "opencode" and event.get("type") == "step_finish":
                tokens = limits.object_or_empty(limits.object_or_empty(event.get("part")).get("tokens"))
                if tokens:
                    cache = limits.object_or_empty(tokens.get("cache"))
                    self.add("input_tokens", tokens.get("input"))
                    self.add("output_tokens", tokens.get("output"))
                    self.add("cache_read_tokens", cache.get("read", 0))
                    self.add("cache_write_tokens", cache.get("write", 0))
                    self.add("tokens", tokens.get("input"), tokens.get("output"), tokens.get("reasoning", 0),
                             cache.get("read", 0), cache.get("write", 0))
            elif provider == "opencode" and isinstance(usage, dict):
                # Import a terminal inference usage event, not every stream delta.
                details = usage.get("opencode", {})
                if not isinstance(details, dict):
                    return
                tokens = details.get("tokens", {})
                if isinstance(tokens, dict):
                    self.add("input_tokens", tokens.get("input"))
                    self.add("output_tokens", tokens.get("output"))
                    self.add("cache_read_tokens", tokens.get("cache_read", 0))
                    self.add("cache_write_tokens", tokens.get("cache_write_5m", 0), tokens.get("cache_write_1h", 0))
                    self.add("tokens", tokens.get("input"), tokens.get("output"), tokens.get("cache_read", 0),
                             tokens.get("cache_write_5m", 0), tokens.get("cache_write_1h", 0))
                self.add("api_cost_usd", details.get("list_cost"))
                if details.get("billing_source") in ("go", "go-plus"):
                    key = "opencode:" + details["billing_source"] + ":allowance-usd"
                    if self.values["quota_key"] not in (None, key):
                        self.values["quota_units"] = None
                        self.incomplete.add("quota_units")
                    self.add("quota_units", details.get("allowance"))
                    self.values["quota_key"] = key if "quota_units" not in self.incomplete else None
        except (ValueError, TypeError):
            return

    def add(self, key, *values):
        if key in self.incomplete:
            return
        if values and all(type(v) in (int, float) and math.isfinite(v) and v >= 0 for v in values):
            self.values[key] = (self.values[key] or 0) + sum(values)
        else:
            self.values[key] = None
            self.incomplete.add(key)


def collect(workspace, host, role, provider, model, effort, duration, exit_code, usage, task_id=None, context=None, difficulty=None, inferred=False):
    if os.environ.get("ARCH_ADVISOR_TELEMETRY", "1") == "0":
        return None
    try:
        level = difficulty or os.getenv("ARCH_ADVISOR_DIFFICULTY")
        row = record(workspace, host, {"difficulty": level or ("complex" if role == "complex" else "standard"),
            "classifier": "rules-v1" if inferred else "explicit" if level else "role", "role": "second-opinion" if role == "2nd-advisor" else role,
            "provider": provider, "model": model, "effort": effort or None,
            "task_id": task_id or os.environ.get("ARCH_ADVISOR_TASK_ID"),
            "context": context or os.environ.get("ARCH_ADVISOR_TASK_CLASS", "general"),
            "duration_seconds": duration, "exit_code": exit_code, **usage.values, "usage_source": "cli"})
        print(f"ADAPTIVE_TASK_ID: {row['task_id']} (outcome unknown; record verification with adaptive feedback)", file=sys.stderr)
        return row
    except (AdaptiveError, OSError, sqlite3.Error):
        print("WARN: local adaptive evidence could not be recorded; provider result is unchanged", file=sys.stderr)
        return None


def thread_id(line):
    if '"thread.started"' not in line:
        return None
    try:
        event = json.loads(line)
        return event["thread_id"] if event.get("type") == "thread.started" else None
    except (ValueError, KeyError, AttributeError, TypeError):
        return None


def capture(args):
    if args.fallback:
        return capture_lane(args)
    argv = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not argv:
        raise AdaptiveError("capture requires a command after --")
    # The lane supplies one complete specification. Generic capture keeps stdin inherited.
    data = sys.stdin.buffer.read() if args.classify_stdin else None
    inferred = data is not None and not args.difficulty and not os.getenv("ARCH_ADVISOR_DIFFICULTY")
    if inferred:
        args.difficulty = infer_difficulty(data[:2048].decode("utf-8", "ignore").casefold(), args.role)
    started, usage = time.monotonic(), Usage(args.resume)
    process = subprocess.Popen(argv, env={**os.environ, "ARCH_ADVISOR_NESTED": "1"},
                               stdin=subprocess.PIPE if data is not None else None,
                               stdout=subprocess.PIPE, text=True, errors="replace", start_new_session=True)
    previous = {}
    def forward(sig, frame):
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            pass
    try:
        for sig in (signal.SIGINT, signal.SIGTERM):
            previous[sig] = signal.signal(sig, forward)
        if data is not None:
            # Drain stdout concurrently so a large specification cannot deadlock the CLI.
            from threading import Thread
            def deliver():
                try:
                    with process.stdin as stream:
                        stream.buffer.write(data)
                except BrokenPipeError:
                    pass
            writer = Thread(target=deliver, daemon=True)
            writer.start()
        for line in process.stdout:
            sys.stdout.write(line)
            sys.stdout.flush()
            usage.feed(line, args.provider)
            thread = thread_id(line)
            if thread:
                print(f"CODEX_THREAD_ID: {thread} (resume it for corrections)", file=sys.stderr, flush=True)
        code = process.wait()
        if data is not None:
            writer.join()
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    code = 128 - code if code < 0 else code
    collect(args.cd, args.host, args.role, args.provider, args.model, args.effort,
            time.monotonic() - started, code, usage, args.task_id, args.context, args.difficulty, inferred)
    return code


def capture_lane(args):
    import fallback

    role = fallback.base_role(args.role)
    key = "2nd-advisor" if role == "second-opinion" else role
    workspace = args.cd
    context = args.context or os.getenv("ARCH_ADVISOR_TASK_CLASS", "general")
    raw = claude_config.categories(claude_config.base_config(claude_config.config_path(workspace), key, workspace),
                                  workspace, context)
    automatic = raw["lanes"][key].get("model") == autoselect.AUTO
    model, effort = args.model or None, args.effort
    if args.resume and args.provider not in limits.exhausted():
        try:
            model, effort = threads.settings(args.resume, workspace, args.explicit_effort)
        except (threads.ThreadError, OSError) as error:
            raise AdaptiveError(str(error)) from None
    primary = fallback.Choice(args.provider, model, effort)
    # smoke.sh marks its read-only probe with telemetry disabled and a private arch-smoke directory.
    probe = (os.getenv("ARCH_ADVISOR_TELEMETRY") == "0" and args.fallback == "read-only"
             and args.final is not None and args.final.parent.name.startswith("arch-smoke."))
    data = b"" if args.dry_run else sys.stdin.buffer.read()
    inferred = not args.difficulty and not os.getenv("ARCH_ADVISOR_DIFFICULTY")
    level = infer_difficulty(data[:2048].decode("utf-8", "ignore").casefold(), role) if inferred else args.difficulty

    def announce(choice, argv):
        if not choice.model and not args.resume:
            print(f"WARN: no automatic model choice yet; using your {choice.provider.capitalize()} default model. Check scripts/adaptive.py models.", file=sys.stderr)
        if args.dry_run:
            print(f"DRY lane={args.role} provider={choice.provider} model={choice.model or '<codex default>'} "
                  f"effort={choice.effort or '<codex default>'} sandbox={args.fallback} workspace={workspace}")

    result = fallback.run(role, workspace, data, args.fallback, args.final, args.timeout, primary=primary,
                          automatic=automatic, resume=args.resume, probe=probe, dry=args.dry_run, stream=True,
                          explicit_effort=args.explicit_effort, host=args.host, task_id=args.task_id,
                          context=args.context, difficulty=level, inferred=inferred, announce=announce)
    if result.reason:
        print(f"REASON: {result.reason}", file=sys.stderr)
    if result.code == 0 and result.choice and result.choice.provider != "codex" and not args.final and result.advice:
        print(result.advice)
    return result.code


def option(row):
    return {key: row.get(key) for key in ("provider", "model", "effort")}


def tasks(db, scope, days, role=None, context=None):
    raw = db.execute("SELECT * FROM runs WHERE scope=? ORDER BY created,rowid", (scope,)).fetchall()
    outcomes = {r["task_id"]: dict(r) for r in db.execute("SELECT * FROM outcomes WHERE scope=?", (scope,))}
    grouped = defaultdict(list)
    for r in raw:
        grouped[r["task_id"]].append((r["created"], json.loads(r["payload"])))
    result = []
    for task_id, attempts in grouped.items():
        if attempts[-1][0] < time.time() - days * 86400:
            continue
        rows = [r for _, r in attempts]
        first, outcome = rows[0], outcomes.get(task_id, {})
        if role is not None and (first["role"], first["context"]) != (role, context):
            continue
        task = {"task_id": task_id, "exit_code": rows[-1]["exit_code"], "source": first["usage_source"], "role": first["role"], "context": first["context"],
                "option": option(first), "last_option": option(rows[-1]), "attempts": len(rows), "outcome": outcome.get("outcome", "unknown"),
                "evidence": outcome.get("evidence"), "last_attempt_at": attempts[-1][0]}
        task.update(difficulty=first.get("difficulty", "unknown" if first["usage_source"] == "hook" else "standard"),
                    classifier=first.get("classifier", "legacy"),
                    interruptions=sum(r["exit_code"] == 130 for r in rows),
                    technical_failures=sum(r["exit_code"] not in (0, 130) for r in rows),
                    escalations=sum(option(x) != option(y) for x, y in zip(rows, rows[1:])))
        status = rows[-1].get("technical_status", "inconclusive")
        if status == "passed" and len(rows) > 1:
            status = "recovered"
        signals = {k: sum(r.get("signals", {}).get(k, 0) for r in rows) for k in SIGNALS}
        if (status == "inconclusive" and task["exit_code"] == 0 and not signals["tests"]
                and all("signals" in r for r in rows)):
            status = "not_tested"
        task.update(technical_status=status, intent_source=first.get("intent_source", "legacy"), signals=signals)
        for metric in (*METRICS, *BREAKDOWN):
            task[metric] = sum(r[metric] for r in rows) if all(r.get(metric) is not None for r in rows) else None
        keys = {r["quota_key"] for r in rows}
        task["quota_key"] = next(iter(keys)) if len(keys) == 1 else None
        if task["quota_key"] is None:
            task["quota_units"] = None
        result.append(task)
    revision = digest([[grouped[t["task_id"]], outcomes.get(t["task_id"])] for t in result])
    return result, revision


def wilson(successes, count, z):
    p = successes / count
    center = (p + z * z / (2 * count)) / (1 + z * z / count)
    width = z * math.sqrt(p * (1 - p) / count + z * z / (4 * count * count)) / (1 + z * z / count)
    return [max(0, center - width), min(1, center + width)]


def analyze(task_rows, role, context, metric, quota_key, min_samples, confidence):
    groups = defaultdict(list)
    unknown = 0
    for task in task_rows:
        if task["role"] != role or task["context"] != context:
            continue
        if task["outcome"] == "unknown":
            unknown += 1
            continue
        if task.get("source") == "hook" and task["option"]["effort"] is None:
            continue  # Unresolved effort cannot support a model+effort recommendation.
        groups[json.dumps(task["option"], sort_keys=True)].append(task)
    summaries = []
    for key, rows in sorted(groups.items()):
        n, success = len(rows), sum(r["outcome"] == "accepted" for r in rows)
        costs = [r[metric] for r in rows if r[metric] is not None and
                 (metric != "quota_units" or r["quota_key"] == quota_key)]
        summaries.append({"option": json.loads(key), "tasks": n, "accepted": success,
                          "acceptance_rate": success / n,
                          "first_pass_accepted": sum(comparisons.first_pass(r) for r in rows),
                          "mean_resource": mean(costs) if len(costs) == n else None,
                          "resource_per_accepted_task": sum(costs) / success if success and len(costs) == n else None,
                          "attempts": sum(r["attempts"] for r in rows), "samples": costs,
                          "evidence": [{k: r[k] for k in ("task_id", "outcome", "evidence")} for r in rows],
                          "eligible_evidence": n >= min_samples and len(costs) == n})
    eligible = [row for row in summaries if row["eligible_evidence"]]
    for row in summaries:
        count = len(eligible) if row["eligible_evidence"] else len(summaries)
        z = NormalDist().inv_cdf(1 - (1 - confidence) / (2 * count))
        row["quality_interval"] = wilson(row["accepted"], row["tasks"], z)
    return summaries, eligible, unknown


def personal_frontier(options):
    return [r for r in options if not any(
        other["acceptance_rate"] >= r["acceptance_rate"] and other["mean_resource"] <= r["mean_resource"]
        and (other["acceptance_rate"] > r["acceptance_rate"] or other["mean_resource"] < r["mean_resource"])
        for other in options)]


def performance_trend(observations, task):
    comparable = [row for row in observations if row["option"] == task["option"]
                  and row["role"] == task["role"] and row["context"] == task["context"]
                  and row["difficulty"] == task["difficulty"]]
    assessed = sorted((row for row in comparable if row["outcome"] != "unknown"),
                      key=lambda row: (row["last_attempt_at"], row["task_id"]))
    recent = assessed[-10:]
    previous = assessed[-20:-10]
    trend = {"option": task["option"], "difficulty": task["difficulty"], "assessed": len(assessed),
             "unassessed": len(comparable) - len(assessed), "status": "collecting"}
    for label, rows in (("recent", recent), ("previous", previous)):
        if rows:
            trend[label] = {"tasks": len(rows), "accepted": sum(row["outcome"] == "accepted" for row in rows),
                            "first_pass_accepted": sum(comparisons.first_pass(r) for r in rows),
                            "mean_seconds": mean(row["duration_seconds"] for row in rows),
                            "retries": sum(row["attempts"] - 1 for row in rows)}
    if len(previous) < 10:
        return trend

    z = NormalDist().inv_cdf(.975)
    old_lo, old_hi = wilson(trend["previous"]["accepted"], len(previous), z)
    new_lo, new_hi = wilson(trend["recent"]["accepted"], len(recent), z)
    old_times = [row["duration_seconds"] for row in previous]
    new_times = [row["duration_seconds"] for row in recent]
    low, high = saving_interval(old_times, new_times, .95, digest([old_times, new_times]))
    trend.update(status="compared",
                 first_pass_delta=(trend["recent"]["first_pass_accepted"]-trend["previous"]["first_pass_accepted"])/10,
                 mean_seconds_delta=trend["recent"]["mean_seconds"]-trend["previous"]["mean_seconds"],
                 acceptance="lower" if new_hi < old_lo else "higher" if new_lo > old_hi else "inconclusive",
                 time="slower" if high < 0 else "faster" if low > 0 else "inconclusive")
    return trend


def feedback_summary(workspace, host, task_id, parser, *, local=False, observations=None):
    if observations is None:
        with connect() as db:
            observations, _ = tasks(db, scope_id(workspace, host), 30)
    task = next((o for o in observations if o["task_id"] == task_id), None)
    if task is None:
        return {"status": "outside-30-day-window"}
    groups, eligible, unknown = analyze(observations, task["role"], task["context"],
                                        "duration_seconds", None, 10, .95)
    fields = ("option", "tasks", "accepted", "attempts", "first_pass_accepted", "mean_resource", "resource_per_accepted_task")
    summary = {"role": task["role"], "context": task["context"], "window_days": 30,
            "metric": "duration_seconds", "unknown_outcomes": unknown,
            "options": [{k: g[k] for k in fields} for g in groups],
            "ready_to_compare": len(eligible) >= 2, "trend": performance_trend(observations, task)}
    decision = {"role": task["role"], "context": task["context"], "from": task["option"], "action": "collect"}
    summary["recommendation"] = decision
    summary["availability"] = "observed" if local else "catalog"
    if summary["trend"].get("acceptance") == "lower" or summary["trend"].get("time") == "slower":
        decision["action"] = "evaluate_alternative"
    if summary["ready_to_compare"]:
        args = parser.parse_args(["--cd", str(workspace), "--host", host, "suggest",
                                  "--role", task["role"], "--context", task["context"], "--report-only"])
        try:
            comparison = propose(args, local=local)
            summary["suggestions"] = comparison["suggestions"]
            summary["comparisons"] = comparison["comparisons"]
            summary["ready_to_compare"] = comparison["can_compare"]
            decision["from"] = comparison["current"]
            decision["window"] = comparison["comparison_window"]
            if comparison["comparison_window"] == "latest_assessed_per_option":
                decision["action"] = "evaluate_alternative"
            elif comparison["can_compare"]:
                decision["action"] = "keep"
            else:
                decision["action"] = "collect"
            pending = [p for p in summary["suggestions"] if p["status"] == "pending"]
            if pending:
                best = max(pending, key=comparisons.preference)
                decision.update(action="recommend_change", to=best["to"], reason=best["reason"],
                                proposal_id=best["id"], axis=best["axis"], per_accepted=best["per_accepted"],
                                baseline_tasks=best["baseline"]["tasks"], candidate_tasks=best["candidate"]["tasks"],
                                quality_bound=best["quality_difference_lower_bound"])
        except (AdaptiveError, OSError, ValueError, sqlite3.Error, subprocess.SubprocessError):
            summary["comparison_status"] = "unavailable"
            decision["action"] = "comparison_unavailable"
    return summary


def saving_interval(baseline, candidate, confidence, seed=None):
    if min(baseline) == max(baseline) and min(candidate) == max(candidate):
        return [baseline[0]-candidate[0]]*2
    rng = random.Random(seed or digest([baseline, candidate]))
    values = sorted(mean(rng.choices(baseline, k=len(baseline))) - mean(rng.choices(candidate, k=len(candidate)))
                    for _ in range(1000))
    tail = (1 - confidence) / 2
    return [values[int(tail * len(values))], values[min(len(values) - 1, int((1 - tail) * len(values)))]]


def timing_review(rows, settings=(None, ())):
    """Describe complete direct turns, even when quality is still unassessed."""
    grouped = defaultdict(list)
    for row in sorted(rows, key=lambda o: o["last_attempt_at"]):
        if row["source"] == "hook" and row["exit_code"] == 0:
            grouped[json.dumps(row["option"], sort_keys=True)].append(row)
    result = {"observed": [], "action": "collect"}
    eligible = []
    for group in grouped.values():
        tokens = [r["tokens"] for r in group if r["tokens"] is not None]
        result["observed"].append(dict(option=group[-1]["option"], tasks=len(group),
            mean_seconds=mean(r["duration_seconds"] for r in group), token_samples=len(tokens),
            mean_tokens=mean(tokens) if tokens else None,
            assessed=sum(r["outcome"] != "unknown" for r in group)))
        if len(group) >= 10 and group[-1]["option"]["effort"] is not None:
            eligible.append(group)
    if len(eligible) < 2:
        return result
    last = max((group[-1] for group in grouped.values()), key=lambda row: row["last_attempt_at"])
    current = last.get("last_option", last["option"])
    baseline = next((group for group in eligible if group[-1]["option"] == current), None)
    if baseline is None:
        return result
    result["comparisons"] = []
    for group in eligible:
        if group is baseline or any(r["outcome"] == "rejected" or r["attempts"] > 1
                                    or r.get("technical_status") in ("failed", "recovered") for r in group):
            continue
        if all(sum(r["outcome"] != "unknown" for r in g) >= 10 for g in (baseline, group)):
            continue  # Let the assessed comparison decide.
        comparison = comparisons.compare(baseline, group, "duration_seconds", 10, .95, len(eligible),
                                         saving_interval, wilson, timing=True)
        if not permitted(settings, last, current, comparison["to"]):
            comparison["blocked"] = "preference"
        result["comparisons"].append(comparison)
        if comparison["blocked"]:
            continue
        interval = comparison["saving_interval"]
        if interval[0] > result.get("saving_interval", [0])[0]:
            result.update(action="evaluate_only", role=last["role"], context=last["context"],
                          to=group[-1]["option"], samples=len(baseline)+len(group), saving_interval=interval,
                          axis=comparison["axis"])
            result["from"] = current
    return result


def consumption(db, scopes, cutoff):
    """Actual attempts in the window, independently of first-option task accounting."""
    groups = defaultdict(list)
    for scope in scopes:
        for item in db.execute("""SELECT * FROM (
                SELECT payload,created,row_number() OVER (PARTITION BY task_id ORDER BY created,rowid)>1 AS retry
                FROM runs WHERE scope=?) WHERE created>=?""", (scope, cutoff)):
            row = json.loads(item["payload"])
            read, total = row.get("cache_read_tokens"), row.get("tokens")
            # Provider totals already include cache reads. Writes are new input.
            row["new_tokens"] = total-read if read is not None and total is not None and total >= read else None
            inputs = row.get("input_tokens")
            if row["provider"] == "codex":
                inputs = inputs-read if read is not None and inputs is not None and inputs >= read else None
            row["uncached_input_tokens"] = inputs
            row["retry"] = item["retry"]
            groups[json.dumps(option(row), sort_keys=True)].append(row)
    result = []
    for key, group in sorted(groups.items()):
        resources = {}
        for metric in (*METRICS, *BREAKDOWN, "uncached_input_tokens", "new_tokens"):
            values = [r[metric] for r in group if r.get(metric) is not None]
            units = {r.get("quota_key") for r in group if r.get(metric) is not None}
            known = sum(values) if values and (metric != "quota_units" or len(units) == 1) else None
            resources[metric] = dict(samples=len(values), measured=known,
                                     total=known if len(values) == len(group) else None)
        result.append(dict(option=json.loads(key), attempts=len(group), retries=sum(r["retry"] for r in group),
                           technical_failures=sum(r["exit_code"] not in (0, 130) for r in group),
                           interruptions=sum(r["exit_code"] == 130 for r in group),
                           quota_key=group[0].get("quota_key") if resources["quota_units"]["total"] is not None else None,
                           resources=resources))
    return result


def preferences(db, scope):
    import recommend
    profile = recommend.profile_path()
    try:
        providers = recommend.read_json(profile).get("providers") if profile.exists() else None
    except recommend.RecommendationError:
        return None
    rejected = [json.loads(row[0]) for row in db.execute(
        "SELECT payload FROM proposals WHERE scope=? AND status='rejected'", (scope,))]
    return providers, rejected


def permitted(settings, task, baseline, candidate):
    if settings is None:
        return False
    providers, rejected = settings
    return (not providers or candidate["provider"] in providers) and not any(
        p["role"] == task["role"] and p["context"] == task["context"]
        and p["to"] == candidate and p["from"] == baseline for p in rejected)


def advisory(group, projects, settings):
    if settings is None:
        return []
    items = comparisons.advisory(group, projects)
    for item in items:
        if not permitted(settings, group[0], item["from"], item["to"]):
            item.update(action="collect", blocked="preference")
    return items


def report(workspace, host, parser, context="general"):
    with connect() as db:
        scope = scope_id(workspace, host)
        rows, _ = tasks(db, scope, 30)
        cutoff = time.time()-30*86400
        peers = monitor.peer_scopes(db, host, scope, cutoff)
        actual = consumption(db, [scope], cutoff)
        host_actual = consumption(db, [scope, *peers], cutoff)
        projects = [rows]
        settings = preferences(db, scope)
        if rows:
            for peer in peers:
                projects.append(tasks(db, peer, 30)[0])
        events = db.execute("SELECT event, count(*) FROM hook_events WHERE scope=? AND created>=? GROUP BY event",
                            (scope, cutoff)).fetchall()
        exclusions = db.execute("""SELECT role, context, difficulty, event, count(*) AS turns
            FROM hook_events WHERE scope=? AND created>=?
            AND event NOT IN ('submitted','stop','recorded','feedback','correction')
            GROUP BY role,context,difficulty,event""", (scope, cutoff)).fetchall()
    categories = defaultdict(list)
    for row in rows:
        categories[row["role"], row["context"]].append(row)
    result = []
    benchmark = evaluations(workspace, host, context, rows, categories=categories)
    for group in categories.values():
        last = max(group, key=lambda r: r["last_attempt_at"])
        summary = feedback_summary(workspace, host, last["task_id"], parser, local=True, observations=group)
        evaluation = next((e for e in benchmark["categories"] if e["role"] == last["role"] and e["context"] == last["context"]), None)
        if evaluation:
            summary["evaluation"] = evaluation
        summary["timing"] = timing_review(group, settings)
        summary["advisory"] = advisory(group, projects, settings)
        details = defaultdict(list)
        for row in group:
            details[(row["difficulty"], json.dumps(row["option"], sort_keys=True))].append(row)
        summary["segments"] = [
            dict(difficulty=level, option=json.loads(choice), trend=performance_trend(items, items[-1]),
                 **comparisons.describe(items, (*METRICS, *BREAKDOWN)))
            for (level, choice), items in sorted(details.items())]
        result.append(summary)
    benchmark.pop("categories")
    return {"host": host, "window_days": 30, "hook_events": dict(events), "consumption": actual,
            "host_consumption": host_actual, "evaluations": benchmark,
            "excluded_turns": [dict(row) for row in exclusions], "categories": result}


def current(workspace, host, role, context="general"):
    if context.startswith("direct-") or role not in ("routine", "complex", "second-opinion"):
        return None
    if host == "codex":
        import advisor
        try:
            config, _ = advisor.effective(Path(workspace).resolve(), context)
            provider, model, effort, _ = advisor.selection(config, role)
        except advisor.ConfigError as error:
            raise AdaptiveError(str(error)) from None
        return {"provider": provider, "model": model, "effort": effort}
    key = "2nd-advisor" if role == "second-opinion" else role
    path = claude_config.config_path(workspace)
    base = claude_config.base_config(path, key, workspace)
    entry = claude_config.finalize(claude_config.categories(base, workspace, context))["lanes"][key]
    return {"provider": "codex", "model": entry["model"], "effort": entry.get("default_effort")}


def availability(args):
    import recommend
    providers = args.providers
    if not providers:
        path = recommend.profile_path()
        try:
            providers = recommend.read_json(path).get("providers") if path.exists() else None
        except recommend.RecommendationError as error:
            raise AdaptiveError(str(error)) from None
    if not isinstance(providers, list) or not providers or any(p not in PROVIDERS for p in providers):
        raise AdaptiveError("Select active subscriptions with --providers claude codex [opencode]")
    try:
        catalog = recommend.read_json(args.catalog) if args.catalog else recommend.fetch_json(recommend.CATALOG_URL)
        override = recommend.read_json(args.available) if args.available else None
        entries, warnings = recommend.available_models(catalog, providers, override)
    except recommend.RecommendationError as error:
        raise AdaptiveError(str(error)) from None
    return {(r["provider"], r["model_id"]) for r in entries}, warnings


def supported(host, role, choice):
    return role in ("routine", "complex", "second-opinion") and (
        choice["provider"] == "codex" or host == "codex" and role == "second-opinion" and choice["provider"] == "claude")


def evidenced_baseline(rows, configured, eligible, allowed=None):
    if configured in eligible:
        return configured
    choices = [o for o in rows if (allowed is None or (o["option"]["provider"], o["option"]["model"]) in allowed)
               and (configured is None or all(o["option"][k] == configured[k] for k in ("provider", "model")))]
    matching = [o for o in choices if o["option"] in eligible]
    if matching or (choices and configured is None):
        return max(matching or choices, key=lambda o: (o["last_attempt_at"], o["task_id"]))["option"]
    return configured


def propose(args, *, local=False):
    scope = scope_id(args.cd, args.host)
    margin = args.quality_margin
    if margin is None:
        margin = .10 if args.role == "routine" else .05
    if not local:
        allowed, warnings = availability(args)
    with connect() as db:
        observations, revision = tasks(db, scope, args.days, args.role, args.context)
        if local:
            # Hooks must remain offline. Only consider models actually seen on this host.
            allowed = {(o["option"]["provider"], o["option"]["model"]) for o in observations}
            import recommend
            profile = recommend.profile_path()
            if profile.exists():
                try:
                    providers = recommend.read_json(profile).get("providers")
                except recommend.RecommendationError as error:
                    raise AdaptiveError("Invalid local subscription profile") from error
                if providers:
                    allowed = {pair for pair in allowed if pair[0] in providers}
            warnings = ["Observed locally. Check current availability before changing models."]
        configured = current(args.cd, args.host, args.role, args.context)
        baseline_choice = configured
        if getattr(args, "current", None):
            if baseline_choice is not None:
                raise AdaptiveError("--current is only for roles without a configurable lane")
            baseline_choice = json.loads(args.current.read_text())
            if (not isinstance(baseline_choice, dict) or set(baseline_choice) != {"provider", "model", "effort"}
                    or baseline_choice["provider"] not in PROVIDERS or baseline_choice["effort"] not in (None, *EFFORTS)):
                raise AdaptiveError("--current must contain provider, model and effort")
            valid_text(baseline_choice["model"], "current model")
        # Prefer an evidenced setting over an untested default or a one-off experiment.
        if not getattr(args, "current", None):
            _, supported_groups, _ = analyze(observations, args.role, args.context, args.metric,
                                              args.quota_key, args.min_samples, args.confidence)
            baseline_choice = evidenced_baseline(observations, configured, [g["option"] for g in supported_groups], allowed)
        observations = [o for o in observations if (o["option"]["provider"], o["option"]["model"]) in allowed or o["option"] == baseline_choice]
        comparison_window = "all_assessed_in_window"
        if baseline_choice is not None and args.metric == "duration_seconds" and len({r["difficulty"] for r in observations}) == 1:
            trend = performance_trend(observations, dict(role=args.role, context=args.context, option=baseline_choice, difficulty=observations[0]["difficulty"]))
            if trend.get("acceptance") == "lower" or trend.get("time") == "slower":
                recent = defaultdict(list)
                for row in sorted(observations, key=lambda o: (o["last_attempt_at"], o["task_id"])):
                    if row["role"] == args.role and row["context"] == args.context and row["outcome"] != "unknown":
                        recent[json.dumps(row["option"], sort_keys=True)].append(row)
                observations = [row for rows in recent.values() for row in rows[-args.min_samples:]]
                comparison_window = "latest_assessed_per_option"
        groups, eligible, unknown = analyze(observations, args.role, args.context, args.metric, args.quota_key, args.min_samples, args.confidence)
        observed = [g for g in groups if g["mean_resource"] is not None]
        baseline = next((g for g in eligible if g["option"] == baseline_choice), None)
        suggestions, comparisons_made = [], []
        def assessed(choice):
            return [r for r in observations if r["option"] == choice and r["outcome"] != "unknown"]
        # Raw averages can reverse after standardisation. Never prune by them here.
        for candidate in eligible:
            choice = candidate["option"]
            if not baseline or choice == baseline_choice or (choice["provider"], choice["model"]) not in allowed:
                continue
            if choice["effort"] in catalog.HEAVY:
                continue  # Never suggested, even when it did well here: it can cost several times more.
            comparison = comparisons.compare(assessed(baseline_choice), assessed(choice), args.metric,
                                             args.min_samples, args.confidence, len(eligible), saving_interval, wilson)
            comparisons_made.append(comparison)
            if comparison["blocked"]:
                continue
            quality_bound = comparison["quality_difference_lower_bound"]
            interval = comparison["saving_interval"]
            faster = interval[0] > 0 and quality_bound >= -margin
            better_quality = quality_bound > 0 and interval[0] >= 0
            if not (faster or better_quality):
                continue
            proposal_id = digest([scope, args.role, args.context, args.metric, args.quota_key, baseline_choice, choice])[:20]
            value = {**comparison, "id": proposal_id, "host": args.host, "role": args.role, "context": args.context,
                     "from": baseline_choice, "configured": configured, "to": choice, "revision": revision, "days": args.days,
                     "metric": args.metric, "quota_key": args.quota_key, "quality_margin": margin,
                     "reason": "resource_saving" if faster else "higher_acceptance", "comparison_window": comparison_window,
                     "confidence": args.confidence, "quality_difference_lower_bound": quality_bound,
                     "saving_interval": interval, "baseline": {k: v for k, v in baseline.items() if k != "samples"},
                     "candidate": {k: v for k, v in candidate.items() if k != "samples"},
                     "route_supported": configured is not None and supported(args.host, args.role, choice), "generated_at": time.time()}
            existing = db.execute("SELECT status FROM proposals WHERE id=?", (proposal_id,)).fetchone()
            status = existing[0] if existing else "pending"
            if status == "pending":
                db.execute("INSERT OR REPLACE INTO proposals VALUES (?,?,?,?,?)", (proposal_id, scope, status, json.dumps(value), time.time()))
            value["status"] = status
            suggestions.append(value)
        suggestions.sort(key=comparisons.preference, reverse=True)
        policy = db.execute("SELECT enabled FROM policies WHERE scope=?", (scope,)).fetchone()
        auto = bool(policy and policy[0])
    result = {"role": args.role, "context": args.context, "metric": args.metric,
              "min_samples": args.min_samples, "window_days": args.days,
              "quality_margin": margin, "confidence": args.confidence,
              "current": baseline_choice, "unknown_outcomes": unknown,
              "comparison_window": comparison_window, "comparisons": comparisons_made,
              "can_compare": any(c["blocked"] != "insufficient_difficulty_coverage" for c in comparisons_made),
              "options": [{k: v for k, v in g.items() if k != "samples"} for g in groups],
              "personal_frontier": [g["option"] for g in personal_frontier(observed)], "suggestions": suggestions,
              "auto_adjust": auto, "warnings": warnings + [
                  "Observational comparisons within one project/role/task class, not randomized causal evidence.",
                  "Tokens and API list-price estimates are not subscription quota; quota comparisons require the same quota_key.",
                  "Missing outcomes/metrics stay unknown. Retried tasks are attributed to their initial option, including all attempt resources."]}
    if baseline_choice is None:
        result["warnings"].append("No configurable current lane: supply --current JSON to compare a manually selected model. Acceptance records manual advice only.")
    if auto and not local and not getattr(args, "report_only", False):
        print("WARNING: AUTO-ADJUST ENABLED for this project; qualifying supported changes may be applied now.", file=sys.stderr)
        # One change per analysis; never chain promotions from an old baseline.
        pending = [p for p in suggestions if p["status"] == "pending" and p["route_supported"]
                   and p["quality_difference_lower_bound"] >= 0 and p["from"] == p["configured"]]
        if pending and not args.catalog:
            winner = max(pending, key=comparisons.preference)
            verify_account(args, winner)
            result["auto_applied"] = accept(args, winner["id"], allowed)
    return result


def change_project(workspace, host, role, choice, context="general"):
    if not supported(host, role, choice):
        raise AdaptiveError("This provider/role has no execution route; apply the suggestion manually")
    if os.environ.get("ARCH_ADVISOR_CONFIG") or os.environ.get("ARCH_ADVISOR_CODEX_CONFIG"):
        raise AdaptiveError("Explicit configuration override is active; refusing to write an ineffective project preference")
    target = Path(workspace).resolve() / ".arch-advisor" / ("codex.json" if host == "codex" else "claude-categories.json")
    if target.is_symlink() or target.parent.is_symlink():
        raise AdaptiveError("Refusing to replace a symlinked project configuration")
    before = target.read_text() if target.exists() else None
    data = json.loads(before) if before is not None else {}
    if host == "codex":
        import advisor
        catalog.check(**choice)
        patch = data.setdefault("categories", {}).setdefault(context, {})
        lane = patch.setdefault("lanes", {}).setdefault(role, {})
        if role == "second-opinion":
            lane["provider"] = choice["provider"]
            lane = lane.setdefault(choice["provider"], {})
        lane.update(model=choice["model"], effort=choice["effort"])
        try:
            config, _ = advisor.load_user()
            advisor.project_config(config, data, context)
        except advisor.ConfigError as error:
            raise AdaptiveError(str(error)) from None
    else:
        path = claude_config.config_path(workspace)
        key = "2nd-advisor" if role == "second-opinion" else role
        lane = json.loads(Path(path).read_text())["lanes"][key]
        valid_text(choice["model"], "model")
        levels = claude_config.allowed(path, choice["model"], lane.get("efforts"), catalog.read())
        if choice["effort"] is not None and (lane.get("efforts") is None or choice["effort"] not in (levels or [])):
            raise AdaptiveError("Suggested effort is not declared in this lane; update its allowlist explicitly")
        data.setdefault(context, {})[key] = dict(model=choice["model"], default_effort=choice["effort"])
    after = json.dumps(data, indent=2) + "\n"
    atomic_write(target, after.encode())
    return {"before": before, "after_hash": digest(after), "filename": target.name}


def local_samples(rows, choice):
    sample = [r for r in rows if r["option"] == choice]
    assessed = [r for r in sample if r["outcome"] != "unknown"]
    return dict(tasks=len(sample), verified=len(assessed),
                accepted=sum(r["outcome"] == "accepted" for r in assessed),
                mean_seconds=mean(r["duration_seconds"] for r in sample) if sample else None,
                mean_tokens=mean(r["tokens"] for r in sample) if sample and all(
                    r["tokens"] is not None for r in sample) else None)


def evaluate(workspace, host, context, role, rows, cache, candidates):
    group = [r for r in rows if r["role"] == role and r["context"] == context]
    configured = current(workspace, host, role, context)
    if not configured and not group and context == "general":
        direct = [r for r in rows if r["role"] == role and r["source"] == "hook"
                  and r["last_option"]["provider"] == host and r["context"].startswith("direct-")]
        if direct:
            context = max(direct, key=lambda r: r["last_attempt_at"])["context"]
            group = [r for r in direct if r["context"] == context]
    group = [dict(r, option=catalog.resolved(r["option"], cache)) for r in group]
    if configured and configured == autoselect.option(
            "second-opinion-claude" if role == "second-opinion" and configured["provider"] == "claude" else role):
        # One notice covers every automatic lane; see autoselect.notice.
        return {"role": role, "context": context, "from": configured, "configured": configured,
                "action": "keep", "reason": "automatic_selection"}
    if configured and configured["model"] is None:
        # Accepting a benchmark proposal here would pin a lane that is waiting for its first automatic choice.
        return {"role": role, "context": context, "from": None, "configured": configured,
                "action": "keep", "reason": "automatic_selection_pending"}
    baseline = catalog.resolved(configured, cache)
    counts = defaultdict(int)
    for task in group:
        if task["outcome"] != "unknown" and (task["source"] != "hook" or task["option"]["effort"] is not None):
            counts[json.dumps(task["option"], sort_keys=True)] += 1
    verified = [json.loads(k) for k, n in counts.items() if n >= 10]
    if baseline:
        baseline = evidenced_baseline(group, baseline, verified)
    elif group:
        baseline = catalog.resolved(max(group, key=lambda r: r["last_attempt_at"])["last_option"], cache)
    benchmark = cache["benchmark"]
    floor = benchmark["thresholds"][role]
    result = {"role": role, "context": context, "from": baseline, "configured": configured,
              "action": "keep", "baseline": local_samples(group, baseline), **floor}
    if context.startswith("direct-") and not group:
        return dict(result, reason="no_observed_task")
    eligible = [r for r in candidates if r["intelligence"] >= floor["min_intelligence"]
                and r["option"]["effort"] not in catalog.HEAVY]
    if not eligible:
        return dict(result, reason="no_eligible_model")
    if configured and host == "claude":
        path = claude_config.config_path(workspace)
        key = "2nd-advisor" if role == "second-opinion" else role
        declared = claude_config.read_object(path)["lanes"][key].get("efforts")
        eligible = [r for r in eligible if r["option"]["provider"] != "codex" or r["option"]["effort"] is None
                    or r["option"]["effort"] in (claude_config.allowed(path, r["option"]["model"], declared, cache) or [])]
        if not eligible:
            return dict(result, reason="lane_restriction")
    # Prefer an actionable comparison. A manual-only winner must not displace a valid lane.
    routed = [r for r in eligible if supported(host, role, r["option"])] if configured else [
        r for r in eligible if r["option"]["provider"] == host]
    winner = min(routed or eligible, key=lambda r: (r["cost_per_task_usd"], -r["intelligence"],
                                                   r["option"]["model"], r["option"]["effort"] or ""))
    choice = winner["option"]
    before = next((r for r in candidates if r["option"] == baseline), None)
    if baseline == choice:
        return dict(result, reason="already_selected")
    if before and before["intelligence"] >= floor["min_intelligence"] and (
            before["cost_per_task_usd"] < winner["cost_per_task_usd"] or
            before["cost_per_task_usd"] == winner["cost_per_task_usd"] and before["intelligence"] >= winner["intelligence"]):
        return dict(result, reason="no_reference_gain")
    if any(t["option"] == choice and (t["outcome"] == "rejected" or t["attempts"] > 1
            or t["technical_status"] in ("failed", "recovered")) for t in group):
        return dict(result, reason="local_regression")
    if baseline in verified and len(verified) >= 2:
        return dict(result, reason="use_verified_comparison")
    reference = dict(source=benchmark["source"], version=benchmark["version"], before=before, after=winner,
                     intelligence_delta=winner["intelligence"] - before["intelligence"] if before else None,
                     saving_usd_per_task=before["cost_per_task_usd"] - winner["cost_per_task_usd"] if before else None)
    scope = scope_id(workspace, host)
    notice_id = digest(["benchmark", scope, role, context, baseline, choice])
    revision = digest(group)
    identity = [notice_id, configured, reference, floor, revision, benchmark["updated"]]
    return dict(result, action="evaluate_only", kind="benchmark", notice_id=notice_id, id=digest(identity)[:20], host=host, to=choice,
                candidate=local_samples(group, choice), reference=reference, generated_at=benchmark["updated"], revision=revision,
                reason="insufficient_verified_evidence", route_supported=bool(configured and routed),
                local_gains={"quality": None, "duration_seconds": None, "tokens": None, "quota_units": None})


def evaluations(workspace, host, context, rows=None, notify=False, categories=()):
    cache = catalog.read()
    candidates = catalog.eligible(cache)
    result = dict(status=cache.get("status", {"catalog": "empty"}), updated=cache.get("benchmark", {}).get("updated"),
                  new=cache.get("new", []), stale=catalog.due(cache), roles=[], categories=[],
                  cost_basis="AA API benchmark USD per task. Local quality, time and usage gains are unknown.")
    if not candidates:
        return result
    scope = scope_id(workspace, host)
    with connect() as db:
        if rows is None:
            rows, _ = tasks(db, scope, 30)
        settings = preferences(db, scope)
        if notify:
            active = db.execute("SELECT role,context FROM active_turns WHERE session=?", (notify,)).fetchone()
            categories = [tuple(active)] if active else []
        roles = [(role, context) for role in ROLES]
        for role, category in dict.fromkeys([*categories, *roles]):
            try:
                item = evaluate(workspace, host, category, role, rows, cache, candidates)
            except (AdaptiveError, OSError, ValueError, TypeError, KeyError):
                item = dict(role=role, context=category, action="keep", reason="configuration_unavailable")
            if category == context:
                result["roles"].append(item)
            if (role, category) in categories:
                result["categories"].append(item)
            if item["action"] != "evaluate_only":
                continue
            if not permitted(settings, item, item["from"], item["to"]):
                item.update(status="rejected")
                if settings:
                    for prior in settings[1]:
                        if prior.get("notice_id") == item["notice_id"]:
                            item["id"] = prior["id"]
                            break
                continue
            db.execute("INSERT OR IGNORE INTO proposals VALUES (?,?,?,?,?)",
                       (item["id"], scope, "pending", json.dumps(item), time.time()))
            stored = db.execute("SELECT status FROM proposals WHERE id=?", (item["id"],)).fetchone()
            item.update(status=stored[0])
            if stored[0] == "pending":
                if notify and (item["from"] or item["route_supported"]) and db.execute(
                        "INSERT OR IGNORE INTO notices VALUES (?)", (item["notice_id"],)).rowcount:
                    result.setdefault("notices", []).append(item)
    return result


def check_evaluation(args, value, db, scope):
    cache = catalog.read()
    rows, _ = tasks(db, scope, 30)
    item = evaluate(args.cd, args.host, value["context"], value["role"], rows, cache, catalog.eligible(cache)) if cache.get("benchmark") else {}
    if (item.get("id") != value["id"] or item.get("generated_at") != value["generated_at"]
            or item.get("revision") != value["revision"]
            or item.get("route_supported") != value["route_supported"]):
        raise AdaptiveError("Benchmark, availability, configuration or evidence changed. Run report again.")
    if not permitted(preferences(db, scope), value, value["from"], value["to"]):
        raise AdaptiveError("This option is excluded by a previous decision")


def verify_account(args, value):
    provider, model, effort = (value["to"][key] for key in ("provider", "model", "effort"))
    if args.catalog:
        if (provider, model) not in availability(args)[0]:
            raise AdaptiveError("Model excluded from supplied catalog")
    if args.providers and provider not in args.providers:
        raise AdaptiveError("Model excluded from selected availability")
    if args.available:
        allowed = json.loads(args.available.read_text()).get(provider, [])
        if not isinstance(allowed, list) or model not in allowed:
            raise AdaptiveError("Model excluded from selected availability")
    if provider != "opencode":
        try:
            models, _ = catalog.discover(provider)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError):
            raise AdaptiveError("Could not verify the current account catalog") from None
        matches = catalog.aliases(provider, model, models) or [model]
        if any(m not in models or (effort is not None and effort not in models[m]) for m in matches):
            raise AdaptiveError("Model or effort no longer available")


def configure_project(args):
    import advisor
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise AdaptiveError("Use configure from an interactive terminal")
    valid_text(args.context, "task class")
    role = advisor.picker("Project lane", [*advisor.LANES, "Cancel"], "routine")
    if role == "Cancel":
        return {"status": "cancelled"}
    before = current(args.cd, args.host, role, args.context)
    if not before:
        raise AdaptiveError("This context is manual")
    path = claude_config.config_path(args.cd)
    key = "2nd-advisor" if role == "second-opinion" else role
    declared = claude_config.read_object(path)["lanes"][key].get("efforts")
    choice = advisor.pick_option(role, "codex", before, lambda model, cache: claude_config.allowed(path, model, declared, cache))
    if advisor.picker(f"Save {choice['model']} / {choice['effort'] or 'inherit'} for {args.context}?", ["Cancel", "Save"], "Cancel") == "Save":
        change_project(args.cd, args.host, role, choice, args.context)
        return {"status": "saved", "to": choice}
    return {"status": "cancelled"}


def accept(args, proposal_id, allowed=None):
    scope = scope_id(args.cd, args.host)
    with connect() as db:
        def pending():
            row = db.execute("SELECT payload FROM proposals WHERE id=? AND scope=? AND status='pending'",
                             (proposal_id, scope)).fetchone()
            if not row:
                raise AdaptiveError("No pending proposal with this ID in this project/host")
            return json.loads(row[0])
        value = pending()
        if value.get("kind") == "benchmark":
            if not 0 <= time.time() - value["generated_at"] < catalog.DAY:
                raise AdaptiveError("Benchmark proposal expired. Refresh and run report again.")
            verify_account(args, value)
        elif allowed is None:
            allowed = availability(args)[0]
            if value["route_supported"] and not args.catalog:
                verify_account(args, value)
        db.execute("BEGIN IMMEDIATE")
        if pending() != value:
            raise AdaptiveError("Proposal changed. Run report again.")
        if value.get("kind") == "benchmark":
            check_evaluation(args, value, db, scope)
        else:
            _, revision = tasks(db, scope, value["days"], value["role"], value["context"])
            if "axis" not in value or revision != value["revision"] or time.time() - value["generated_at"] > 86400:
                raise AdaptiveError("Evidence changed or proposal expired; run suggest again")
            if current(args.cd, args.host, value["role"], value["context"]) != value["configured"]:
                raise AdaptiveError("Current lane changed since the suggestion; run suggest again")
            if (value["to"]["provider"], value["to"]["model"]) not in allowed:
                raise AdaptiveError("Suggested model is no longer in the selected available catalog")
        if not value["route_supported"]:
            db.execute("UPDATE proposals SET status='accepted-manual',updated=? WHERE id=?", (time.time(), proposal_id))
            return {"id": proposal_id, "status": "accepted-manual", "to": value["to"],
                    "instruction": "No configuration changed. Select this model/effort manually in the target application."}
        value["application"] = change_project(args.cd, args.host, value["role"], value["to"], value["context"])
        try:
            db.execute("UPDATE proposals SET status='accepted',payload=?,updated=? WHERE id=?", (json.dumps(value), time.time(), proposal_id))
            db.commit()
        except sqlite3.Error:
            application = value["application"]
            target = Path(args.cd).resolve() / ".arch-advisor" / application["filename"]
            if target.exists() and digest(target.read_text()) == application["after_hash"]:
                if application["before"] is None:
                    target.unlink()
                else:
                    atomic_write(target, application["before"].encode())
            raise
    return {"id": proposal_id, "status": "accepted", "from": value["from"], "to": value["to"], "scope": "project"}


def decide(args):
    scope = scope_id(args.cd, args.host)
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM proposals WHERE id=? AND scope=?", (args.id, scope)).fetchone()
        if not row:
            raise AdaptiveError("Unknown proposal in this project/host")
        if args.action == "undo":
            if row["status"] != "accepted":
                raise AdaptiveError("Only an applied proposal can be undone")
            application = json.loads(row["payload"])["application"]
            target = Path(args.cd).resolve() / ".arch-advisor" / application["filename"]
            if target.is_symlink() or target.parent.is_symlink() or not target.exists() or digest(target.read_text()) != application["after_hash"]:
                raise AdaptiveError("Project configuration changed after acceptance; refusing to overwrite it")
            if application["before"] is None:
                target.unlink()
            else:
                atomic_write(target, application["before"].encode())
            status = "undone"
        else:
            if row["status"] not in ("pending", "rejected") and not (row["status"] == "undone" and args.action == "reopen"):
                raise AdaptiveError("Only pending/rejected proposals can be rejected or reopened")
            status = "rejected" if args.action == "reject" else "pending"
        if args.action == "reopen":
            db.execute("DELETE FROM notices WHERE id=?", (json.loads(row["payload"]).get("notice_id", args.id),))
        db.execute("UPDATE proposals SET status=?,updated=? WHERE id=?", (status, time.time(), args.id))
    return {"id": args.id, "status": status}


def build_parser(default_host):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", choices=("claude", "codex"), default=default_host)
    parser.add_argument("--cd", type=Path, default=Path.cwd())
    sub = parser.add_subparsers(dest="action", required=True)
    capture_parser = sub.add_parser("capture", help="Wrap a CLI and collect numeric usage locally")
    capture_parser.add_argument("--role", choices=(*ROLES, "2nd-advisor"), required=True)
    capture_parser.add_argument("--provider", choices=PROVIDERS, required=True)
    capture_parser.add_argument("--model", required=True)
    capture_parser.add_argument("--effort", choices=EFFORTS)
    capture_parser.add_argument("--task-id")
    capture_parser.add_argument("--resume", help="Codex thread being continued; its earlier tokens are not counted again")
    capture_parser.add_argument("--context")
    capture_parser.add_argument("--classify-stdin", action="store_true", help=argparse.SUPPRESS)
    capture_parser.add_argument("--difficulty", choices=DIFFICULTIES)
    capture_parser.add_argument("--fallback", choices=("read-only", "workspace-write"), help=argparse.SUPPRESS)
    capture_parser.add_argument("--final", type=Path, help=argparse.SUPPRESS)
    capture_parser.add_argument("--timeout", type=int, help=argparse.SUPPRESS)
    capture_parser.add_argument("--dry-run", action="store_true", help=argparse.SUPPRESS)
    capture_parser.add_argument("--explicit-effort", help=argparse.SUPPRESS)
    capture_parser.add_argument("command", nargs=argparse.REMAINDER)
    importer = sub.add_parser("record", help="Import one normalized observation; no prompts or responses")
    importer.add_argument("file", type=Path)
    outcome = sub.add_parser("feedback", help="Record verified terminal task outcome")
    outcome.add_argument("task_id")
    outcome.add_argument("outcome", choices=("accepted", "rejected", "unknown"))
    outcome.add_argument("--evidence", required=True, help="Short local test/run/review reference, not raw output")
    health = sub.add_parser("doctor", help="Read hook health and coverage for both hosts without creating history")
    health.add_argument("--inspect", action="store_true", help="Ask installed clients for Codex hook trust and Claude login status")
    sub.add_parser("catalog", help="Show cached models, efforts and benchmark status")
    import recommend
    models = sub.add_parser("models", help="Show the automatic model choice and any newer suggestion")
    models.add_argument("--update", action="store_true", help="Choose again from current data, for every project")
    models.add_argument("--table", action="store_true", help="Show the choice per kind of work as a table")
    selection = models.add_mutually_exclusive_group()
    selection.add_argument("--undo", action="store_true", help="Restore the choice before the last update")
    selection.add_argument("--subscriptions", nargs="+", choices=recommend.PROVIDERS, help="Save subscriptions and update the choices")
    selection.add_argument("--available-again", choices=PROVIDERS, help="Clear a recorded subscription limit")
    sub.add_parser("refresh", help="Refresh client and AA data without inference").add_argument("--available", type=Path)
    if default_host == "claude":
        sub.add_parser("configure", help="Choose a project model and effort").add_argument("--context", default="general")
    sub.add_parser("report", help="Offline timings and advice by category").add_argument("--context", default=os.getenv("ARCH_ADVISOR_TASK_CLASS", "general"))
    listing = sub.add_parser("history")
    listing.add_argument("--days", type=int, default=30)
    suggestion = sub.add_parser("suggest", help="Personal frontier and evidence-backed change proposals")
    suggestion.add_argument("--role", choices=ROLES, required=True)
    suggestion.add_argument("--context", default="general")
    suggestion.add_argument("--report-only", action="store_true", help="Report suggestions without applying model changes")
    suggestion.add_argument("--current", type=Path, help="JSON provider/model/effort for a manually selected session or verifier")
    suggestion.add_argument("--metric", choices=METRICS, default="duration_seconds")
    suggestion.add_argument("--quota-key")
    suggestion.add_argument("--min-samples", type=int, default=10)
    suggestion.add_argument("--confidence", type=float, default=.95)
    suggestion.add_argument("--quality-margin", type=float,
                            help="Uncertainty margin for advice only (routine .10, others .05). Use 0 for strict.")
    suggestion.add_argument("--days", type=int, default=30)
    acceptance = sub.add_parser("accept")
    acceptance.add_argument("id")
    for child in (suggestion, acceptance):
        child.add_argument("--providers", nargs="+", choices=PROVIDERS)
        child.add_argument("--available", type=Path)
        child.add_argument("--catalog", type=Path, help="Offline models.dev snapshot (disables auto-apply)")
    for action in ("reject", "reopen", "undo"):
        sub.add_parser(action).add_argument("id")
    policy = sub.add_parser("auto-adjust", help="Off by default; enabled mode applies when suggest runs")
    policy.add_argument("mode", choices=("status", "enable", "disable"))
    policy.add_argument("--acknowledge", action="store_true")
    return parser


def main(argv=None, default_host="codex"):
    parser = build_parser(default_host)
    args = parser.parse_args(argv)
    try:
        if not args.cd.is_dir():
            raise AdaptiveError("Workspace does not exist")
        if args.action == "capture":
            return capture(args)
        if args.action == "doctor":
            value = {host: monitor.doctor(state_dir()/"history.sqlite3", host, scope_id(args.cd, host))
                     for host in ("claude", "codex")}
            if args.inspect:
                monitor.inspect_clients(args.cd, value)
        elif args.action == "report":
            value = report(args.cd, args.host, parser, valid_text(args.context, "task class"))
        elif args.action == "catalog":
            value = catalog.read()
        elif args.action == "models":
            if args.available_again:
                limits.clear(args.available_again)
                if not args.table:
                    print(f"{args.available_again} marked available.")
                    return 0
            try:
                if args.subscriptions:
                    import recommend
                    subscriptions = list(dict.fromkeys(args.subscriptions))
                    recommend.save_profile(recommend.profile_path(), subscriptions)
                    cache = catalog.read()
                    # The key may have been added after the daily check that missed it.
                    keyless = cache.get("status", {}).get("aa") == "key_unavailable"
                    if keyless or catalog.due(cache):
                        cache = catalog.refresh(force=keyless, available=cache.get("available"))
                    aa = cache.get("status", {}).get("aa")
                    if aa != "ok" or cache.get("refresh_status") == "busy" or not catalog.eligible(cache):
                        atomic_write(autoselect.pending_path(), json.dumps(sorted(subscriptions)).encode())
                        print("Subscriptions saved. " + (
                            "Add an Artificial Analysis key with `recommend` so models can be chosen." if aa == "key_unavailable"
                            else "The model choice will be updated at the next daily check."))
                        return 0
                    value = autoselect.update(cache)
                else:
                    value = autoselect.undo() if args.undo else autoselect.update() if args.update else autoselect.selection()
            except ValueError as error:
                raise AdaptiveError(str(error)) from None
            if args.table or args.subscriptions:
                print(autoselect.table())
                for provider, until in limits.active().items():
                    print(f"{provider} is exhausted until {limits.local_time(until)}")
                return 0
            value = dict(value, suggested=autoselect.changes(catalog.read()))
        elif args.action == "refresh":
            value = catalog.refresh(available=json.loads(args.available.read_text()) if args.available else None)
        elif args.action == "configure":
            value = configure_project(args)
        elif args.action == "record":
            value = record(args.cd, args.host, json.loads(args.file.read_text()))
        elif args.action == "feedback":
            feedback(args.cd, args.host, args.task_id, args.outcome, args.evidence)
            value = {"task_id": args.task_id, "outcome": args.outcome}
            value["performance"] = feedback_summary(args.cd, args.host, args.task_id, parser)
        elif args.action in ("history", "suggest"):
            if not 1 <= args.days <= 3650:
                raise AdaptiveError("days must be between 1 and 3650")
            if args.action == "history":
                with connect() as db:
                    value = {"tasks": tasks(db, scope_id(args.cd, args.host), args.days)[0]}
            else:
                if not 2 <= args.min_samples <= 100000 or not .8 <= args.confidence < 1 or (args.quality_margin is not None and not 0 <= args.quality_margin <= .2):
                    raise AdaptiveError("Invalid evidence policy: min-samples >=2; confidence 0.8..<1; quality-margin 0..0.2")
                if args.metric == "quota_units" and not args.quota_key:
                    raise AdaptiveError("quota_units requires --quota-key; different plan units must not be combined")
                value = propose(args)
        elif args.action == "accept":
            value = accept(args, args.id)
        elif args.action in ("reject", "reopen", "undo"):
            value = decide(args)
        else:
            scope = scope_id(args.cd, args.host)
            if args.mode == "enable":
                print("WARNING: AUTO-ADJUST will change supported project lane models when suggest finds sufficient evidence. Session models and unsupported routes are never changed. Use undo to revert, or auto-adjust disable to stop.", file=sys.stderr)
                if not args.acknowledge:
                    raise AdaptiveError("Enabling requires --acknowledge after reading the warning")
            with connect() as db:
                if args.mode != "status":
                    db.execute("INSERT OR REPLACE INTO policies VALUES (?,?)", (scope, int(args.mode == "enable")))
                row = db.execute("SELECT enabled FROM policies WHERE scope=?", (scope,)).fetchone()
                value = {"auto_adjust": bool(row and row[0]), "trigger": "suggest command", "scope": "project"}
        print(json.dumps(value, indent=2, ensure_ascii=False))
        return 0
    except (KeyboardInterrupt, EOFError):
        return 130
    except (AdaptiveError, OSError, ValueError, KeyError, TypeError, sqlite3.Error, subprocess.SubprocessError) as error:
        message = str(error) if isinstance(error, AdaptiveError) else "Invalid local data or unavailable configuration; no raw content logged"
        print("arch-advisor adaptive: " + message, file=sys.stderr)
        return 4


if __name__ == "__main__":
    sys.exit(main())
