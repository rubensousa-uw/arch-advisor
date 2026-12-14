"""Read one local turn. Commands and tool output are inspected in memory only."""
from datetime import datetime
import json
from pathlib import Path
import re
import shlex


SIGNALS = ("tests", "passed", "failed", "inconclusive", "edits", "reviews", "reads")
STATUSES = ("passed", "recovered", "failed", "inconclusive")


def command_kind(command):
    """Recognize a single literal invocation. Never interpret shell programs."""
    args = command
    if isinstance(args, list) and args and all(isinstance(s, str) for s in args):
        if len(args) == 3 and Path(args[0]).name in ("sh", "bash", "zsh") and args[1] in ("-c", "-lc"):
            args = args[2]
    if isinstance(args, str):
        if len(args) > 8192 or re.search(r"[;|\n\r`$<>]", args):
            return None
        try:
            args = shlex.split(args)
        except ValueError:
            return None
        if args[:1] == ["cd"] and args[2:3] == ["&&"]:
            args = args[3:]
        if any("&" in arg for arg in args):
            return None
    if not isinstance(args, list) or not args or not all(isinstance(s, str) for s in args):
        return None
    while args and (args[0] == "env" or re.match(r"^[A-Za-z_]\w*=", args[0])):
        args = args[1:]
    if args and Path(args[0]).name == "rtk":
        args = args[2:] if args[1:2] == ["bypass"] else args[1:]
        if args[:1] == ["read"]:
            return "reads"
    if args[:2] == ["uv", "run"] or args[:2] == ["poetry", "run"]:
        args = args[2:]
    if not args:
        return None
    name = Path(args[0]).name
    if name in ("rg", "grep", "cat", "ls", "find", "head", "tail", "less"):
        return "reads"
    if name == "git" and args[1:2] in (["diff"], ["show"]):
        return "reviews"
    if name == "apply_patch":
        return "edits"
    if re.fullmatch(r"python(?:3(?:\.\d+)?)?", name):
        args = args[1:]
        while args and args[0] in ("-B", "-u", "-I", "-q"):
            args = args[1:]
        if args[:1] == ["-m"] and args[1:2] in (["pytest"], ["unittest"]):
            return "tests"
    if (name in ("pytest", "py.test", "jest", "vitest", "phpunit", "rspec") or
            name in ("go", "cargo", "npm", "pnpm", "yarn", "bun", "dotnet", "swift", "mvn", "gradlew")
            and (args[1:2] == ["test"] or args[1:3] == ["run", "test"]) or
            name == "npx" and (args[1:2] in (["jest"], ["vitest"]) or args[1:3] == ["playwright", "test"])):
        return "tests"
    return None


def verdict(output, success):
    """Require a test summary and a compatible process result. Empty suites prove nothing."""
    if not isinstance(output, str) or success is None:
        return "inconclusive"
    text = re.sub(r"\x1b\[[0-9;]*m", "", output[-16384:])
    failed = re.search(r"(?im)\b[1-9]\d* (?:failed|errors?)\b|^FAILED\b|^FAIL(?:\s|$)|test result: FAILED", text)
    if failed:
        return "failed" if not success else "inconclusive"
    passed = re.search(r"(?im)\b[1-9]\d* (?:passed|passing)\b|^(?-i:ok)[ \t]+[^\s(]+[ \t]+(?:[\d.]+s|\(cached\))|^PASS\s*$|"
                       r"^Ran [1-9]\d* tests?\b[^\n]*\s+OK\b", text)
    if not passed or not success or re.search(r"(?i)no tests (?:ran|found|to run)|\[no test files\]", text):
        return "inconclusive"
    ran = re.search(r"Ran (\d+) tests?", text)
    skipped = re.search(r"skipped=(\d+)", text)
    return "inconclusive" if ran and skipped and ran[1] == skipped[1] else "passed"


class Signals:
    def __init__(self):
        self.counts = dict.fromkeys(SIGNALS, 0)
        self.results = {}

    def add(self, kind, command, output, success):
        if not kind:
            return
        if kind == "tests":
            result = verdict(output, success)
            self.counts[result] += 1
            self.results[str(command)] = result
        elif not success:
            return
        elif kind == "edits":
            # A test that predates a subsequent edit cannot verify that edit.
            self.results = {key: value for key, value in self.results.items() if value != "passed"}
        self.counts[kind] += 1

    def status(self):
        results = set(self.results.values())
        if "failed" in results:
            return "failed"
        if results == {"passed"}:
            return "recovered" if self.counts["failed"] else "passed"
        return "inconclusive"


def entries(path, offset, started, host):
    if not path or path.stat().st_size < (offset or 0):
        return
    with path.open("rb") as stream:
        # Only Codex context may precede the submission offset.
        start = max(0, (offset or 0) - (1048576 if host == "codex" else 0))
        if start:
            stream.seek(start - 1)
            if stream.read(1) != b"\n":
                stream.readline()
        for line in stream:
            try:
                entry = json.loads(line)
                if not isinstance(entry, dict):
                    continue
                if stream.tell() - len(line) < (offset or 0) and entry.get("type") != "turn_context":
                    continue
                if offset is None and host == "claude":
                    if datetime.fromisoformat(entry["timestamp"].replace("Z", "+00:00")).timestamp() < started:
                        continue
            except (KeyError, ValueError, TypeError, AttributeError):
                continue
            yield entry


def inspect_turn(host, event, path, offset, started):
    import adaptive as a
    model, effort = event.get("model"), event.get("effort")
    totals, signals = a.Usage(), Signals()
    messages, pending = {}, {}
    seen, models = set(), set()
    turn = event.get("turn_id")
    for entry in entries(path, offset, started, host):
        kind = entry.get("type")
        if host == "codex":
            p = entry.get("payload")
            if not turn or not isinstance(p, dict) or p.get("turn_id") != turn:
                continue
            if p.get("thread_id", p.get("session_id", event["session_id"])) != event["session_id"]:
                continue
            if kind == "turn_context":
                model, effort = p.get("model", model), p.get("effort", effort)
            elif kind == "token_usage_record":
                model = p.get("model", model)
                counters = p.get("turn_token_usage")
                if isinstance(counters, dict):
                    totals = a.Usage()
                    totals.feed({"type": "turn.completed", "usage": counters}, host)
                    if counters.get("total_tokens") is not None:
                        totals.values["tokens"] = a.valid_number(counters["total_tokens"], "tokens")
                    if model:
                        models.add(model)
            elif kind == "event_msg" and p.get("type") == "item_completed":
                item = p.get("item")
                if not isinstance(item, dict) or not item.get("id") or item["id"] in seen:
                    continue
                seen.add(item["id"])
                status = item.get("status")
                if item.get("type") == "FileChange" and status == "completed":
                    signals.add("edits", None, None, True)
                elif item.get("type") == "CommandExecution":
                    cmd = item.get("command", item.get("argv"))
                    code = item.get("exit_code")
                    success = None
                    if type(code) is int and status in ("completed", "failed"):
                        success = code == 0 and status == "completed"
                    signals.add(command_kind(cmd), cmd, item.get("aggregated_output"), success)
            continue
        if entry.get("sessionId") != event["session_id"] or entry.get("isSidechain"):
            continue
        msg = entry.get("message")
        if not isinstance(msg, dict):
            continue
        if kind == "assistant" and msg.get("model") and not msg["model"].startswith("<"):
            model, effort = msg["model"], entry.get("effort", effort)
            models.add(model)
            if msg.get("id"):
                messages[msg["id"]] = msg.get("usage")
        for block in msg.get("content") or []:
            if not isinstance(block, dict):
                continue
            if kind == "assistant" and block.get("type") == "tool_use" and block.get("id"):
                name = block.get("name")
                data = block.get("input")
                cmd = data.get("command") if name == "Bash" and isinstance(data, dict) else None
                tool = {"Read": "reads", "Grep": "reads", "Glob": "reads", "Edit": "edits",
                        "Write": "edits", "MultiEdit": "edits"}.get(name) or command_kind(cmd)
                if block["id"] not in seen:
                    seen.add(block["id"])
                    pending[block["id"]] = (tool, cmd)
            elif kind == "user" and block.get("type") == "tool_result":
                pair = pending.pop(block.get("tool_use_id"), None)
                if not pair:
                    continue
                error = block.get("is_error")
                success = not error if isinstance(error, bool) else None
                details = entry.get("toolUseResult")
                if isinstance(details, dict) and any(details.get(k) for k in (
                        "interrupted", "backgroundTaskId", "timedOutAfterMs")):
                    success = None
                output = block.get("content")
                if isinstance(output, list):
                    output = "\n".join(b["text"] for b in output if isinstance(b, dict) and isinstance(b.get("text"), str))
                signals.add(*pair, output, success)
    for tool_id, (tool, _) in pending.items():
        if tool == "tests":
            signals.add(tool, ("pending", tool_id), None, None)
    if len(models) > 1:
        return None, None, {}, signals
    if messages and all(isinstance(item, dict) for item in messages.values()):
        for item in messages.values():
            totals.feed({"type": "result", "usage": item}, "claude")
    return model, effort if effort in a.EFFORTS else None, totals.values, signals
