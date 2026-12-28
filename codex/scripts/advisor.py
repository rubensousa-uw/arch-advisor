#!/usr/bin/env python3
"""Local preferences, terminal pickers and bounded CLI execution. No SDK/API keys."""
import argparse
import copy
import json
import os
from pathlib import Path
import autoselect
import catalog
from autoselect import AUTO
from catalog import EFFORTS
import select
import shlex
import signal
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
DEFAULTS = ROOT / "config/defaults.json"
LANES = ("routine", "complex", "second-opinion")


class ConfigError(ValueError):
    pass


def read_json(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ConfigError(f"Cannot read valid JSON from {path}") from None
    if not isinstance(value, dict):
        raise ConfigError(f"Expected a JSON object in {path}")
    return value


def merge(base, patch, location="config"):
    """Reject typos and malformed shapes rather than silently ignoring settings."""
    if not isinstance(patch, dict):
        raise ConfigError(f"{location} must be an object")
    result = copy.deepcopy(base)
    for key, value in patch.items():
        if key not in base:
            raise ConfigError(f"Unknown setting in {location}")
        if isinstance(base[key], dict):
            result[key] = merge(base[key], value, f"{location}.{key}")
        else:
            result[key] = value
    return result


def validate(config):
    if type(config["config_version"]) is not int or config["config_version"] != 1:
        raise ConfigError("Unsupported config_version; expected 1")
    for name, lane in config["lanes"].items():
        timeout = lane["timeout_seconds"]
        if type(timeout) is not int or not 1 <= timeout <= 86400:
            raise ConfigError(f"{name}: timeout_seconds must be an integer from 1 to 86400")
        if name == "second-opinion":
            if lane["provider"] not in ("codex", "claude"):
                raise ConfigError("second-opinion provider must be codex or claude")
            selections = (lane["codex"], lane["claude"])
        else:
            selections = (lane,)
        for selection in selections:
            model = selection["model"]
            if not catalog.valid_id(model):
                raise ConfigError(f"{name}: invalid model ID (use an ID or alias, without spaces)")
            effort = selection["effort"]
            if effort not in (None, AUTO, *EFFORTS):
                raise ConfigError(f"{name}: effort must be null, auto or one of {', '.join(EFFORTS)}")
    return config


def user_path():
    return Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))).expanduser() / "arch-advisor/config.json"


def load_user():
    defaults = read_json(DEFAULTS)
    saved = read_json(user_path()) if user_path().exists() else {}
    return validate(merge(defaults, saved)), saved


def project_config(config, data, context):
    patch = dict(data)
    categories = patch.pop("categories", {})
    if not isinstance(categories, dict):
        raise ConfigError("categories must be an object")
    base = validate(merge(config, patch))
    return validate(merge(base, categories.get(context, {})))


def effective(workspace, context=None, *, resolve=True):
    config, _ = load_user()
    sources = [str(DEFAULTS)]
    if user_path().exists():
        sources.append(str(user_path()))
    project = workspace / ".arch-advisor/codex.json"
    explicit = os.environ.get("ARCH_ADVISOR_CODEX_CONFIG")
    paths = [project] if project.exists() else []
    if explicit:
        path = Path(explicit).expanduser()
        paths.append(path if path.is_absolute() else workspace / path)
    for path in paths:
        config = project_config(config, read_json(path), context or os.environ.get("ARCH_ADVISOR_TASK_CLASS", "general"))
        sources.append(str(path))
    if not resolve:
        return config, sources
    for name, lane in config["lanes"].items():
        choices = {"-claude": lane["claude"], "": lane["codex"]} if name == "second-opinion" else {"": lane}
        for suffix, choice in choices.items():
            choice["model"], choice["effort"] = autoselect.resolve(name + suffix, choice["model"], choice["effort"])
    return config, sources


def save_user(config):
    # Validate before opening any file; replace atomically, outside the plugin.
    validate(merge(read_json(DEFAULTS), config))
    target = user_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, scratch = tempfile.mkstemp(prefix=".config-", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(config, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(scratch, target)
    finally:
        if os.path.exists(scratch):
            os.unlink(scratch)


def selection(config, name, provider=None, effort=None):
    lane = config["lanes"][name]
    provider = provider or (lane["provider"] if name == "second-opinion" else "codex")
    choice = lane[provider] if name == "second-opinion" else lane
    rung = choice["effort"] if effort is None else (None if effort == "inherit" else effort)
    return provider, choice["model"], rung, lane["timeout_seconds"]


def show(config, sources, as_json=False):
    if as_json:
        print(json.dumps({"sources": sources, **config}, indent=2))
        return
    print("Effective settings (later sources take priority):")
    for source in sources:
        print(f"  {source}")
    for name in LANES:
        provider, model, effort, timeout = selection(config, name)
        print(f"{name}: {provider} / {model or 'client default'} / effort={effort or 'inherit'} / timeout={timeout}s")
    advisor = config["lanes"]["second-opinion"]
    for provider in ("codex", "claude"):
        choice = advisor[provider]
        print(f"  saved {provider}: {choice['model'] or 'client default'} / effort={choice['effort'] or 'inherit'}")


def picker(title, options, current):
    """Arrow-key selector on Unix terminals; numeric selection on other TTYs."""
    index = options.index(current) if current in options else 0
    if os.name != "posix" or os.environ.get("TERM") == "dumb":
        print(title)
        for number, label in enumerate(options, 1):
            print(f"  {number}. {label}")
        while True:
            answer = input(f"Choice [{index + 1}] (q cancels): ").strip()
            if answer.lower() == "q":
                raise KeyboardInterrupt
            if not answer:
                return options[index]
            if answer.isdigit() and 1 <= int(answer) <= len(options):
                return options[int(answer) - 1]
    import termios
    import tty
    fd = sys.stdin.fileno()
    previous = termios.tcgetattr(fd)
    print(f"\n{title} — ↑/↓, Enter; Esc cancels", flush=True)
    try:
        tty.setcbreak(fd)
        sys.stdout.write("\x1b[?25l")
        while True:
            for number, label in enumerate(options):
                sys.stdout.write(f"\x1b[2K{'❯' if number == index else ' '} {label}\n")
            sys.stdout.flush()
            key = os.read(fd, 1)
            if key in (b"\r", b"\n"):
                return options[index]
            if key in (b"", b"\x03", b"\x04", b"q", b"Q"):
                raise KeyboardInterrupt
            if key == b"\x1b":
                # Escape on its own cancels; arrow keys consume their sequence.
                if not select.select([fd], [], [], 0.15)[0]:
                    raise KeyboardInterrupt
                suffix = os.read(fd, 1)
                if suffix in (b"[", b"O") and select.select([fd], [], [], 0.15)[0]:
                    key = os.read(fd, 1)
                else:
                    raise KeyboardInterrupt
            if key in (b"A", b"k"):
                index = (index - 1) % len(options)
            elif key in (b"B", b"j"):
                index = (index + 1) % len(options)
            sys.stdout.write(f"\x1b[{len(options)}A")
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, previous)
        sys.stdout.write("\x1b[?25h")
        sys.stdout.flush()


def pick_option(title, provider, choice, allowed=None):
    cache = catalog.read()
    models = list(cache.get("accounts", {}).get(provider, {}).get("models", {}))
    if cache.get("available") is not None:
        models = [m for m in models if m in cache["available"].get(provider, [])]
    if not allowed:
        models.insert(0, AUTO)
    if choice["model"] and choice["model"] not in models:
        models.append(choice["model"])
    model = picker(f"{title} — {provider} model", models + ["custom"], choice["model"])
    if model == "custom":
        model = input("Model ID: ").strip()
    if not catalog.valid_id(model):
        raise ConfigError("Invalid model ID")
    if model == AUTO:
        return dict(provider=provider, model=AUTO, effort=AUTO)
    levels = allowed(model, cache) if allowed else catalog.levels(provider, model, cache=cache)
    effort = picker(f"{title} — default effort", ["inherit", *(levels or [])], "inherit" if choice["effort"] in (None, AUTO) else choice["effort"])
    return dict(provider=provider, model=model, effort=None if effort == "inherit" else effort)


def configure():
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ConfigError("configure needs an interactive terminal. Use show or set for noninteractive access.")
    config, _ = load_user()
    print(f"User settings: {user_path()}\nProject overrides are not edited. No model calls are made.")
    while True:
        action = picker("Configure", ["Routine", "Complex", "Second opinion", "Save and exit", "Cancel", "Suggest models (Artificial Analysis)", "Refresh catalog"], "Routine")
        if action == "Refresh catalog":
            update = catalog.refresh()
            print(update.get("refresh_status") or update.get("status"))
            continue
        if action == "Suggest models (Artificial Analysis)":
            import recommend
            recommend.main([])
            continue
        if action == "Cancel":
            print("Cancelled; no settings saved.")
            return
        if action == "Save and exit":
            save_user(config)
            print(f"Saved {user_path()}")
            show(config, [str(user_path())])
            return
        name = {"Routine": "routine", "Complex": "complex", "Second opinion": "second-opinion"}[action]
        lane = config["lanes"][name]
        provider = "codex"
        if name == "second-opinion":
            provider = picker("Second opinion — provider", ["codex", "claude"], lane["provider"])
            lane["provider"] = provider
        choice = lane[provider] if name == "second-opinion" else lane
        selected = pick_option(action, provider, choice)
        choice.update(model=selected["model"], effort=selected["effort"])


def set_preference(args):
    config, saved = load_user()
    lane = config["lanes"][args.lane]
    if args.provider and args.lane != "second-opinion":
        raise ConfigError("Only second-opinion has a selectable provider")
    if args.provider is None and args.model is None and args.effort is None:
        raise ConfigError("set requires --provider, --model or --effort")
    if args.lane == "second-opinion":
        provider = args.provider or lane["provider"]
        patch = saved.setdefault("lanes", {}).setdefault(args.lane, {})
        if args.provider:
            patch["provider"] = provider
        choice = patch.setdefault(provider, {})
    else:
        choice = saved.setdefault("lanes", {}).setdefault(args.lane, {})
    if args.model is not None:
        choice["model"] = args.model
    if args.effort is not None:
        choice["effort"] = None if args.effort == "inherit" else args.effort
    provider, model, effort, _ = selection(merge(config, saved), args.lane, args.provider)
    if model != AUTO:
        catalog.check(provider, model, None if effort == AUTO else effort)
    save_user(saved)
    print(f"Saved {user_path()}")


def command(provider, model, effort, workspace, sandbox, final, resume=None):
    if provider == "codex":
        argv = ["codex", "exec", "--json", *(["--model", model] if model else []), "--sandbox", sandbox,
                "-c", 'approval_policy="never"', "--skip-git-repo-check",
                "--cd", str(workspace), *(["--output-last-message", str(final)] if final else [])]
        if effort:
            argv += ["-c", f"model_reasoning_effort={effort}"]
        # Exec options must precede the resume subcommand, which rejects --sandbox and --cd.
        return argv + (["resume", resume] if resume else []) + ["-"]
    # Neither --allowedTools alone nor plan mode guarantees a read-only review.
    # Remove customizations/MCP and all built-in tools except file inspection.
    write = sandbox == "workspace-write"
    argv = ["claude", "-p", *(["--model", model] if model else []), "--output-format", "json",
            "--safe-mode", "--restricted", "--tools", "Read,Grep,Glob,Edit,Write" if write else "Read,Grep,Glob",
            "--allowedTools", "Read,Grep,Glob", "--strict-mcp-config",
            "--mcp-config", '{"mcpServers":{}}', "--permission-mode", "acceptEdits" if write else "dontAsk",
            "--permission-prompts", "none", "--no-session-persistence",
            "--disable-slash-commands", "--no-chrome"]
    if effort:
        argv += ["--effort", effort]
    return argv


def execute(argv, workspace, prompt, timeout, *, env=None, stream=False, on_line=None):
    from threading import Thread

    def forward(sig):
        if os.name != "posix":
            process.terminate()
            return
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            pass

    class Interrupted(BaseException):
        pass

    def interrupt(sig, frame):
        raise Interrupted(sig)

    try:
        process = subprocess.Popen(argv, cwd=workspace, stdin=subprocess.PIPE,
                                   env={**os.environ, "ARCH_ADVISOR_NESTED": "1", **(env or {})},
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    except OSError as error:
        return 127, "", str(error), "unavailable"

    def deliver():
        try:
            with process.stdin as target:
                target.write(prompt.encode() if isinstance(prompt, str) else prompt)
        except BrokenPipeError:
            pass

    def drain(source, lines, target):
        with source:
            for raw in source:
                line = raw.decode("utf-8", "replace")
                lines.append(line)
                if stream:
                    target.write(line)
                    target.flush()
                    if on_line and target is sys.stdout:
                        on_line(line)

    output, errors = [], []
    workers = [Thread(target=drain, args=(process.stdout, output, sys.stdout), daemon=True),
               Thread(target=drain, args=(process.stderr, errors, sys.stderr), daemon=True),
               Thread(target=deliver, daemon=True)]
    previous = {sig: signal.signal(sig, interrupt) for sig in (signal.SIGINT, signal.SIGTERM)}
    status = "complete"
    deadline = None if timeout is None else time.monotonic() + timeout
    try:
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(None if deadline is None else max(0, deadline - time.monotonic()))
        if any(worker.is_alive() for worker in workers):
            raise subprocess.TimeoutExpired(argv, timeout)
        rc = process.wait(None if deadline is None else max(0, deadline - time.monotonic()))
        rc = 128 - rc if rc < 0 else rc
        status = "timeout" if rc in (124, 137) and stream else "provider-error" if rc else "complete"
    except (subprocess.TimeoutExpired, Interrupted) as error:
        sig = error.args[0] if isinstance(error, Interrupted) else signal.SIGTERM
        forward(sig)
        try:
            process.wait(2)
        except subprocess.TimeoutExpired:
            forward(getattr(signal, "SIGKILL", signal.SIGTERM))
            process.wait()
        for worker in workers:
            if worker.ident is not None:
                worker.join(0.2)
        if any(worker.is_alive() for worker in workers):
            forward(getattr(signal, "SIGKILL", signal.SIGTERM))
        rc, status = (128 + sig, "interrupted") if isinstance(error, Interrupted) else (124, "timeout")
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    return rc, "".join(output), "".join(errors), status


def first_choice(args, config, names, workspace):
    """Make the first automatic choice only when a lane about to run needs one."""
    if args.dry_run or getattr(args, "resume", None) or all(
            selection(config, name, getattr(args, "provider", None) if name == "second-opinion" else None)[1] for name in names):
        return config
    autoselect.ensure()
    return effective(workspace, args.context)[0]


def invocation(args, config, name, workspace, probe=False):
    import adaptive
    import fallback
    import limits

    requested = getattr(args, "provider", None) if name == "second-opinion" else None
    provider, model, default, timeout = selection(config, name, requested)
    effort = default if args.effort is None else None if args.effort == "inherit" else args.effort
    configured_model = selection(effective(workspace, args.context, resolve=False)[0], name, requested)[1]
    automatic = configured_model == AUTO and (args.effort is None or effort == default)
    resume = getattr(args, "resume", None)
    if resume and provider not in limits.exhausted():
        import threads
        model, effort = threads.settings(resume, workspace, None if args.effort in (None, "inherit") else args.effort)
    primary = fallback.Choice(provider, model, effort)
    role = "second-opinion-claude" if name == "second-opinion" and provider == "claude" else name
    sandbox = "read-only" if name == "second-opinion" or probe else "workspace-write"
    with tempfile.TemporaryDirectory(prefix="arch-advisor-") as scratch:
        final = Path(scratch) / "final.txt"

        def announce(choice, argv):
            if choice.model is None and not resume:
                print(f"WARN: no automatic model choice yet; using the {choice.provider} default model. Check `adaptive models`.", file=sys.stderr)
            print(f"COMMAND: {shlex.join(argv)}", flush=True)
            print(f"WORKSPACE: {workspace}\nPROVIDER: {choice.provider}\nMODEL_CONFIGURED: {choice.model or 'client default'}"
                  f"\nEFFORT: {choice.effort or 'inherit'}\nTIMEOUT_SECONDS: {timeout}", flush=True)

        prompt, level, inferred = "", args.difficulty, False
        if not args.dry_run:
            prompt = "Respond with exactly OK, without using tools." if probe else sys.stdin.read()
            if not prompt.strip():
                print("ARCH ADVISOR REPORT\nSTATUS: refused\nEXIT_CODE: 2\nREASON: Empty prompt")
                return 2
            if not probe:
                from classification import difficulty
                inferred = not args.difficulty and not os.getenv("ARCH_ADVISOR_DIFFICULTY")
                level = difficulty(prompt[:2048].casefold(), name) if inferred else args.difficulty
                if name == "second-opinion":
                    prompt = ("Independent read-only consultation. Inspect the supplied evidence. "
                              "Do not edit files, run builds/tests, perform external writes, change models "
                              "or delegate. Use only read-only inspection. This invocation opts out of implementation/orchestration; "
                              "other user/project constraints still apply. Return ship, fix-first or "
                              "rethink, decisive risks, file:line findings and missing evidence, under "
                              "300 words. Never claim tests you did not run.\n\nConsultation:\n" + prompt)
                else:
                    prompt = (("Correct your earlier work in this thread. Files may have changed since; read them again. "
                               if resume else "Implement the supplied specification in this workspace. ") + "The caller "
                              "coordinates verification and review. Do not delegate or invoke advisor "
                              "or implementer lanes recursively. Respect user/project constraints. "
                              "Report the changes and actual verification evidence.\n\nSpecification:\n" + prompt)

        result = fallback.run(role, workspace, prompt, sandbox, final, timeout, primary=primary, automatic=automatic,
                              resume=resume, probe=probe, dry=args.dry_run,
                              explicit_effort=None if args.effort == "inherit" else args.effort,
                              task_id=args.task_id, context=args.context, difficulty=level, inferred=inferred, announce=announce)
        rc = result.code
        if args.dry_run and not rc:
            print("STATUS: dry-run (no model invocation)")
            return 0
        print(f"ARCH ADVISOR REPORT\nLANE: {name}\nSTATUS: {result.status}\nEXIT_CODE: {rc}")
        if result.choice:
            actual = result.choice
            model = result.reported[0] if len(result.reported) == 1 else actual.model
            print(f"LANE_PROVIDER: {actual.provider}\nLANE_MODEL: {model or 'client default'}\nLANE_EFFORT: {actual.effort or 'inherit'}")
            if actual.provider == "codex" and name != "second-opinion":
                thread = next(filter(None, map(adaptive.thread_id, result.output.splitlines())), None)
                if thread:
                    print(f"CODEX_THREAD_ID: {thread} (use run {name} --resume for corrections)")
        if result.reported:
            print(f"MODELS_REPORTED: {', '.join(result.reported)}")
        if result.advice:
            print("ORIGINAL RESPONSE:")
            sys.stdout.write(result.advice)
            if not result.advice.endswith("\n"):
                print()
        if rc:
            print(f"REASON: {result.reason or 'CLI failure, timeout, invalid/missing response or unsuccessful probe.'}")
            if result.output:
                print("PROVIDER STDOUT:")
                print(result.output.rstrip())
            if result.errors:
                print("PROVIDER STDERR:", file=sys.stderr)
                print(result.errors.rstrip(), file=sys.stderr)
        return rc


def main():
    import recommend
    if sys.argv[1:2] == ["adaptive"]:
        import adaptive
        return adaptive.main(sys.argv[2:])
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    display = sub.add_parser("show", help="Show effective settings without model calls")
    display.add_argument("--cd", default=os.getcwd())
    display.add_argument("--context")
    display.add_argument("--json", action="store_true")
    sub.add_parser("configure", help="Open local selection lists; no model calls")
    sub.add_parser("adaptive", help="Local history, personal Pareto and accept/reject changes (adaptive --help)")
    recommend.add_arguments(sub.add_parser("recommend", help="Suggest models from the live AA Pareto frontier; no inference"))
    change = sub.add_parser("set", help="Save exact user preferences without model calls")
    change.add_argument("lane", choices=LANES)
    change.add_argument("--provider", choices=("codex", "claude"))
    change.add_argument("--model")
    change.add_argument("--effort", choices=("inherit", AUTO, *EFFORTS))
    for action in ("run", "opinion", "smoke"):
        child = sub.add_parser(action)
        if action == "run":
            child.add_argument("lane", choices=("routine", "complex"))
            child.add_argument("--resume", metavar="THREAD_ID", help="Continue a lane's Codex thread to correct its work")
        if action == "smoke":
            child.add_argument("lane", choices=LANES, nargs="?")
        child.add_argument("--cd", required=True, help="Target workspace, required before override resolution")
        child.add_argument("--effort", choices=("inherit", *EFFORTS))
        child.add_argument("--dry-run", action="store_true")
        child.add_argument("--task-id", help="Reuse for retries of the same task")
        child.add_argument("--difficulty", choices=("simple", "standard", "complex", "unknown"))
        child.add_argument("--context", help="Comparable task class, e.g. python-unit-tests")
        if action != "run":
            child.add_argument("--provider", choices=("codex", "claude"))
    args = parser.parse_args()
    try:
        if args.action == "recommend":
            return recommend.run(args)
        if args.action == "configure":
            configure()
            return 0
        if args.action == "set":
            set_preference(args)
            return 0
        workspace = Path(args.cd).expanduser().resolve()
        if not workspace.is_dir():
            raise ConfigError(f"Workspace does not exist: {workspace}")
        if getattr(args, "difficulty", None):
            # The automatic choice depends on it; see autoselect.option.
            os.environ["ARCH_ADVISOR_DIFFICULTY"] = args.difficulty
        config, sources = effective(workspace, args.context)
        if args.action == "show":
            show(config, sources, args.json)
            return 0
        if args.action == "smoke":
            if args.provider and args.lane in ("routine", "complex"):
                raise ConfigError("--provider only applies to second-opinion")
            names = (args.lane,) if args.lane else LANES
            config = first_choice(args, config, names, workspace)
            codes = [invocation(args, config, name, workspace, probe=True) for name in names]
            return 0 if all(code == 0 for code in codes) else 1
        name = "second-opinion" if args.action == "opinion" else args.lane
        config = first_choice(args, config, (name,), workspace)
        return invocation(args, config, name, workspace)
    except (ConfigError, ValueError, recommend.RecommendationError) as error:
        print(f"ARCH ADVISOR REPORT\nSTATUS: configuration-error\nEXIT_CODE: 4\nREASON: {error}", file=sys.stderr)
        return 4
    except OSError as error:
        print(f"arch-advisor: {error}", file=sys.stderr)
        return 3
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled; no pending settings saved.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
