"""Run a lane on its saved subscription chain."""
from dataclasses import dataclass, replace
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import uuid

import adaptive
import advisor
import autoselect
import catalog
import limits


@dataclass(frozen=True)
class Choice:
    provider: str
    model: str | None
    effort: str | None
    below: bool = False

    @property
    def identity(self):
        return f"{self.provider}/{self.model or 'client-default'}"


@dataclass
class Result:
    code: int
    status: str
    choice: Choice | None = None
    advice: str = ""
    output: str = ""
    errors: str = ""
    reported: tuple = ()
    reason: str = ""


def base_role(role):
    return "second-opinion" if role in ("2nd-advisor", "second-opinion-claude") else role


def ordered(role, blocked):
    rows = autoselect.chain(base_role(role), blocked=blocked)
    if role == "second-opinion-claude":
        saved = autoselect.load()
        # Older selections saved Claude's qualified reviewer in a separate role.
        if ("alternates" not in saved and "claude" not in blocked and "claude" in autoselect.subscriptions()
                and not any(row["provider"] == "claude" for row in rows) and (legacy := autoselect.option(role))):
            rows = [legacy, *rows]
        rows = sorted(rows, key=lambda row: row["provider"] != "claude")
    return rows


def matches(choice, primary):
    return (choice.provider, choice.model) == (primary.provider, primary.model)


def is_writer(choice, writer):
    provider, _, model = (writer or "").partition("/")
    return choice.provider == provider and (choice.identity == writer or bool(catalog.aliases(provider, choice.model, (model,))))


def supports(choice, effort):
    try:
        return effort in catalog.levels(choice.provider, choice.model, fallback=())
    except ValueError:
        return False


def plan(role, workspace, primary, automatic, blocked=(), explicit_effort=None):
    if not automatic:
        return [primary] if primary.provider not in blocked else []
    choices = [Choice(row["provider"], row["model"], row["effort"], row.get("below", False))
               for row in ordered(role, blocked)]
    if not choices:
        subscriptions = autoselect.subscriptions()
        if primary.provider not in blocked and (not subscriptions or primary.provider in subscriptions):
            # The lane's own client keeps working when nothing measured reaches the floor, and the report says so.
            return [replace(primary, below=bool(primary.model))]
        if not autoselect.load():
            # No benchmark yet: another subscribed client can still use its own default model.
            return [Choice(p, None, None) for p in ("codex", "claude") if p in subscriptions and p not in blocked]
    choices = [replace(choice, effort=primary.effort) if matches(choice, primary)
               else replace(choice, effort=explicit_effort) if explicit_effort and supports(choice, explicit_effort)
               else choice for choice in choices]
    if base_role(role) == "second-opinion" and (writer := limits.writer(workspace)):
        choices.sort(key=lambda choice: is_writer(choice, writer))
    return choices


def reason(role, blocked, automatic, resume, probe, skip):
    details = ", ".join(f"{p} until {limits.local_time(until)}" for p, until in blocked.items())
    why = [f"Subscription exhausted: {details}" if details else "No eligible subscription for this lane"]
    if resume:
        why.append("The thread belongs to this client. Start a new run with the full specification.")
    elif probe:
        why.append("The smoke check is specific to this client.")
    elif not automatic:
        why.append("The lane is pinned. An automatic model and effort are required to switch clients.")
    elif base_role(role) in autoselect.STRICT:
        key = base_role(role)
        saved = autoselect.load()
        variant = autoselect.VARIANTS.get((key, os.getenv("ARCH_ADVISOR_DIFFICULTY")))
        if variant in saved.get("roles", {}) or saved.get("alternates", {}).get(variant):
            key = variant
        available = set(autoselect.subscriptions()) - blocked.keys() - set(skip)
        if any(row.get("below") and row["provider"] in available for row in saved.get("alternates", {}).get(key, ())):
            why.append("No remaining subscription reaches the quality floor for this task.")
    return ". ".join(why)


def launch_args(choice, role, workspace, sandbox, final, resume=None, shell=False):
    if choice.provider == "opencode":
        rules = [("*", "deny"), ("read", "allow"), ("glob", "allow"), ("grep", "allow")]
        if sandbox == "workspace-write":
            rules.append(("edit", "allow"))
        rules.append(("external_directory", "deny"))
        env = {"OPENCODE_CONFIG_CONTENT": json.dumps({"permissions": [
            {"action": action, "resource": "*", "effect": effect} for action, effect in rules]})}
        model = f"opencode-go/{choice.model}" + (f"#{choice.effort}" if choice.effort else "")
        binary = shutil.which("opencode") or catalog.opencode_path()
        return [binary, "run", "--standalone", "--format", "json", "--archived", "--title",
                f"arch-advisor {role}", "-m", model], env
    argv = advisor.command(choice.provider, choice.model, choice.effort, workspace, sandbox, final, resume)
    if shell and choice.provider == "codex" and not shutil.which("codex"):
        raise FileNotFoundError("codex not found on PATH")
    return argv, {}


def response(choice, rc, status, output, errors, final, require_advice, probe):
    advice, reported = "", ()
    if choice.provider == "claude":
        event = limits.decode(output)
        if event.get("type") == "result":
            if isinstance(event.get("modelUsage"), dict):
                reported = tuple(event["modelUsage"])
            if rc == 0:
                if event.get("is_error") or event.get("subtype") != "success":
                    rc, status = 1, "provider-error"
                elif isinstance(event.get("result"), str):
                    advice = event["result"]
        elif rc == 0:
            rc, status = 1, "refused"
    elif choice.provider == "opencode" and rc == 0:
        parts, last = [], []
        for line in output.splitlines():
            event = limits.decode(line)
            kind = event.get("type")
            if kind == "step_start":
                parts, last = [], []
            elif kind == "step_finish":
                last, parts = parts, []
            elif kind == "text":
                part = limits.object_or_empty(event.get("part"))
                if isinstance(part.get("text"), str):
                    parts.append(part["text"])
            elif kind == "error":
                rc, status = 1, "provider-error"
        if rc == 0:
            advice = "".join(parts or last)
    elif rc == 0 and final:
        try:
            advice = Path(final).read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            pass
    if rc == 0 and (require_advice or choice.provider != "codex") and not advice.strip():
        rc, status = 1, "refused"
    if probe and rc == 0 and (require_advice or choice.provider != "codex") and advice.strip() != "OK":
        rc, status = 1, "probe-failed"
    if rc == 0 and final and choice.provider != "codex":
        try:
            Path(final).write_text(advice, encoding="utf-8")
        except OSError as error:
            rc, status, errors = 1, "unavailable", str(error)
    return Result(rc, status, choice, advice, output, errors, reported)


def snapshot(workspace):
    try:
        def git(*args):
            return subprocess.check_output(["git", "--no-optional-locks", "-c", "core.fsmonitor=false", *args],
                                           cwd=workspace, stderr=subprocess.DEVNULL, timeout=5)
        # Git does not say when a file it does not track changes again.
        files = [Path(workspace, os.fsdecode(name)) for name in git("ls-files", "-o", "--exclude-standard", "-z").split(b"\0") if name]
        return ([(file, (info := file.lstat()).st_mtime_ns, info.st_size) for file in files],
                git("status", "--porcelain=v1", "-uall", "-z"),
                hashlib.sha256(git("diff", "--no-ext-diff", "--no-textconv", "--binary", "HEAD")).digest())
    except (OSError, subprocess.SubprocessError):
        return None


def tell(message):
    print(message, file=sys.stderr, flush=True)


def tell_exhausted(provider, until):
    tell(f"SUBSCRIPTION_EXHAUSTED: {provider} until {limits.local_time(until)}")


def run(role, workspace, prompt, sandbox, final, timeout, skip=(), partial=False, *,
        primary=None, automatic=True, resume=None, probe=False, dry=False, stream=False,
        explicit_effort=None, host="codex", task_id=None, context=None, difficulty=None, inferred=False,
        announce=None):
    if sandbox not in ("read-only", "workspace-write") or (base_role(role) == "second-opinion" and sandbox != "read-only"):
        raise ValueError("Invalid sandbox for this lane")
    if type(timeout) is not int or timeout < 1:
        raise ValueError("Lane timeout must be a positive integer")
    if primary is None:
        option = autoselect.option(base_role(role) if role == "2nd-advisor" else role)
        primary = Choice(**option) if option else Choice("claude" if role == "second-opinion-claude" else "codex", None, None)
    active = limits.active()
    automatic = automatic and not (resume or probe)
    preferred = ordered(role, skip) if automatic and active else ()
    relevant = {primary.provider, *(row["provider"] for row in preferred)}
    blocked = {p: until for p, until in active.items() if p in relevant}
    choices = plan(role, workspace, primary, automatic, (*active, *skip), explicit_effort)
    for provider, until in blocked.items():
        tell_exhausted(provider, until)
    if dry and choices:
        choice = choices[0]
        if not stream and matches(choice, primary) and choice.model and not resume:
            catalog.check(choice.provider, choice.model, choice.effort)
        if announce:
            argv, _ = launch_args(choice, base_role(role), workspace, sandbox, final, resume)
            announce(choice, argv)
        return Result(0, "dry-run", choice)

    task_id = task_id or os.getenv("ARCH_ADVISOR_TASK_ID") or uuid.uuid4().hex
    writer = limits.writer(workspace) if base_role(role) == "second-opinion" else None
    last = None
    for choice in choices:
        provider = choice.provider
        if provider in blocked:
            continue
        if (until := limits.active().get(provider)) is not None:
            blocked[provider] = until
            tell_exhausted(provider, until)
            continue
        if is_writer(choice, writer):
            tell("REVIEWER_IS_WRITER: yes")
        if explicit_effort and not matches(choice, primary) and choice.effort != explicit_effort:
            tell(f"WARN: dropping explicit effort {explicit_effort} for {provider}/{choice.model}")
        model = choice.model or "client-default"
        before = snapshot(workspace) if not probe else None
        attempt_prompt = prompt
        notes = []
        if provider in ("claude", "opencode") and not probe:
            scope = "read and edit files" if sandbox == "workspace-write" else "read files"
            notes.append(f"You can only {scope} in the workspace. Read CLAUDE.md and AGENTS.md there if present. "
                         "Do not claim to have run any commands. List the commands the caller should run to verify.")
        if partial:
            notes.append("An earlier run stopped because its subscription ran out. Partial changes may be in the "
                         "workspace. Inspect them and continue. Do not start over blindly.")
        if notes:
            suffix = "\n\n" + "\n\n".join(notes) + "\n"
            attempt_prompt += suffix.encode() if isinstance(prompt, bytes) else suffix

        measured = adaptive.Usage(resume)
        started = time.monotonic()
        wall = time.time()
        try:
            argv, env = launch_args(choice, base_role(role), workspace, sandbox, final, resume, shell=stream)
        except FileNotFoundError as error:
            rc, output, errors, status = 3, "", str(error), "unavailable"
        else:
            if not stream and matches(choice, primary) and choice.model and not resume:
                catalog.check(provider, choice.model, choice.effort)
            if announce and last is None:
                announce(choice, argv)
            cap = timeout
            if stream and provider == "codex" and matches(choice, primary):
                timer = shutil.which("gtimeout") or shutil.which("timeout")
                if timer:
                    argv = [timer, str(timeout), *argv]
                    # The timer stops Codex first. This later limit covers a client that ignores it.
                    cap = timeout + 10

            def on_line(line):
                if provider == "codex" and (thread := adaptive.thread_id(line)):
                    tell(f"CODEX_THREAD_ID: {thread} (resume it for corrections)")
            rc, output, errors, status = advisor.execute(argv, workspace, attempt_prompt, cap,
                                                        env=env, stream=stream, on_line=on_line)
        duration = time.monotonic() - started
        notice = limits.notice(provider, output, rc) if status != "interrupted" else None
        if notice is None and status != "interrupted":
            notice = limits.notice(provider, errors, rc)
        after = snapshot(workspace) if notice is not None and not probe else None
        result = response(choice, rc, status, output, errors, final, not stream, probe) if notice is None else Result(
            rc or 1, "subscription-exhausted", choice, output=output, errors=errors,
            reported=tuple(limits.object_or_empty(limits.decode(output).get("modelUsage"))) if provider == "claude" else ())
        if len(result.reported) == 1:
            model = result.reported[0]
        tell(f"LANE_RAN: {provider} {model} effort {choice.effort or 'default'}"
             + (" (below the usual quality floor)" if choice.below else ""))
        if not probe and len(result.reported) <= 1:
            for line in (output,) if provider == "claude" else output.splitlines():
                measured.feed(line, provider)
            adaptive.collect(workspace, host, base_role(role), provider, model,
                             choice.effort, duration, result.code, measured, task_id, context, difficulty, inferred)
        if notice is None:
            if result.code == 0:
                try:
                    limits.clear(provider, seen_before=wall)
                    if not probe and base_role(role) in ("routine", "complex"):
                        limits.record_writer(workspace, provider, model)
                except OSError:
                    tell("WARN: local subscription state could not be updated")
            elif stream and status == "unavailable":
                tell(errors)
            return result
        last = result
        until = limits.reset_time(provider, notice)
        try:
            until = limits.record(provider, until)
        except OSError:
            until = until if limits.epoch(until) and until > time.time() else time.time() + 3600
            tell("WARN: local subscription state could not be updated")
        blocked[provider] = until
        tell_exhausted(provider, until)
        if not probe:
            changed = "unknown" if before is None or after is None else "yes" if before != after else "no"
            tell(f"PARTIAL_CHANGES: {changed}")
            partial = partial or changed == "yes" or sandbox == "workspace-write" and changed == "unknown"

    result = last or Result(75, "subscription-exhausted")
    return replace(result, code=75, reason=reason(role, blocked, automatic, resume, probe, skip))
