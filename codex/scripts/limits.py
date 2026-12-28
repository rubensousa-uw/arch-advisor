"""Local subscription exhaustion and the latest writer per workspace."""
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import select
import signal
import subprocess
import tempfile
import time

import catalog

try:
    import fcntl
except ImportError:  # Windows: writes stay atomic, without the lock
    fcntl = None

PROVIDERS = ("codex", "claude", "opencode")
USAGE_LIMIT = r"\busage[ _]limit[ _](?:reached|exceeded)\b"
CODEX_LIMIT = re.compile(USAGE_LIMIT + r"|\bhit your usage limit\b|\bcredits_depleted\b", re.I)
# Fast mode and a channel's budget have limits of their own; the subscription still works after them.
CLAUDE_LIMIT = re.compile(r"^(?:you['’]ve hit your (?!fast\b|channel)[^\n|]*\blimit\b|(?:claude ai )?usage limit reached\b|"
                          r"(?:you['’]re |your organization is )?out of (?:extra usage|usage credits)\b)", re.I)


def object_or_empty(value):
    return value if isinstance(value, dict) else {}


def decode(text):
    try:
        return object_or_empty(json.loads(text))
    except ValueError:
        return {}


def epoch(value):
    return type(value) in (int, float) and 0 <= value < 100_000_000_000


def read():
    try:
        value = decode((catalog.state_dir() / "limits.json").read_text())
    except (OSError, UnicodeError):
        value = {}
    rows = {provider: row for provider in PROVIDERS if isinstance(row := value.get(provider), dict)
            and epoch(row.get("until")) and epoch(row.get("seen"))}
    rows["writers"] = {key: model for key, model in object_or_empty(value.get("writers")).items()
                       if re.fullmatch(r"[a-f0-9]{64}", key) and isinstance(model, str)
                       and model.partition("/")[0] in PROVIDERS and catalog.valid_id(model.partition("/")[2])}
    return rows


def active():
    now = time.time()
    return {p: row["until"] for p, row in read().items() if p in PROVIDERS and row["until"] > now}


def exhausted():
    return tuple(active())


def local_time(until):
    return datetime.fromtimestamp(until).astimezone().strftime("%Y-%m-%d %H:%M %Z")


def update(change):
    directory = catalog.state_dir()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(directory / "limits.lock", os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(fd, "rb") as lock:
        if fcntl:
            fcntl.flock(lock, fcntl.LOCK_EX)
        rows = read()
        if change(rows):
            catalog.atomic_write(directory / "limits.json", json.dumps(rows).encode())


def record(provider, until=None):
    if provider not in PROVIDERS:
        raise ValueError("Unknown subscription provider")
    now = time.time()
    until = until if epoch(until) and until > now else now + 3600
    update(lambda rows: rows.update({provider: {"until": until, "seen": now}}) or True)
    return until


def clear(provider, *, seen_before=None):
    def remove(rows):
        if provider in PROVIDERS and provider in rows and (seen_before is None or rows[provider]["seen"] <= seen_before):
            del rows[provider]
            return True
        return False
    update(remove)


def workspace_key(workspace):
    return hashlib.sha256(os.fsencode(Path(workspace).resolve())).hexdigest()


def writer(workspace):
    return read()["writers"].get(workspace_key(workspace))


def record_writer(workspace, provider, model):
    key = workspace_key(workspace)
    def remember(rows):
        writers = rows["writers"]
        writers.pop(key, None)
        writers[key] = f"{provider}/{model}"
        rows["writers"] = dict(list(writers.items())[-50:])
        return True
    update(remember)


def notice(provider, output, code):
    if provider == "claude":
        event = decode(output)
        message = event.get("result")
        if (event.get("type") == "result" and event.get("is_error") is True
                and isinstance(message, str) and CLAUDE_LIMIT.match(message)):
            return message
    elif provider == "opencode" or provider == "codex" and code:
        for line in output.splitlines():
            event = decode(line)
            kind = event.get("type")
            error = object_or_empty(event.get("error"))
            message = error.get("message")
            if provider == "codex":
                if kind == "error":
                    message = event.get("message")
                if kind in ("error", "turn.failed") and isinstance(message, str) and CODEX_LIMIT.search(message):
                    return message
            elif kind == "error":
                if error.get("type") in ("provider.go-limit", "provider.free-limit"):
                    return ""
                if isinstance(message, str) and re.search(r"\busage limit (?:reached|exceeded)\b", message, re.I):
                    return message
    return None


def detect(provider, output, code):
    return notice(provider, output, code) is not None


def codex_limits():
    # Keep stdin open until the response arrives. No thread or turn is started.
    def interrupt(sig, frame):
        raise SystemExit(128 + sig)

    previous = signal.signal(signal.SIGTERM, interrupt)
    try:
        with tempfile.TemporaryDirectory() as cwd, subprocess.Popen(
                ["codex", "app-server"], cwd=cwd, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
            try:
                def send(message):
                    proc.stdin.write(json.dumps(dict(jsonrpc="2.0", **message)).encode() + b"\n")
                    proc.stdin.flush()
                send(dict(id=1, method="initialize", params={"clientInfo": {"name": "arch-advisor", "version": "1"}}))
                deadline = time.monotonic() + 5
                buf = b""
                while time.monotonic() < deadline:
                    if not select.select([proc.stdout], [], [], max(0, deadline - time.monotonic()))[0]:
                        break
                    chunk = os.read(proc.stdout.fileno(), 65536)
                    if not chunk or len(buf) > 2**20:
                        break
                    buf += chunk
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        reply = json.loads(line)
                        if reply.get("id") in (1, 2) and "error" in reply:
                            raise ValueError("Quota read unavailable")
                        if reply.get("id") == 1:
                            send(dict(method="initialized"))
                            send(dict(id=2, method="account/rateLimits/read", params={}))
                        elif reply.get("id") == 2:
                            return reply["result"]
            finally:
                proc.kill()
    finally:
        signal.signal(signal.SIGTERM, previous)
    raise ValueError("Quota read timed out")


def reset_time(provider, message):
    if provider == "claude":
        suffix = re.search(r"\|(\d{1,12})\s*$", message)
        return int(suffix[1]) if suffix else None
    if provider == "codex":
        try:
            result = codex_limits()
            meters = [result.get("rateLimits"), *object_or_empty(result.get("rateLimitsByLimitId")).values()]
            return max((window["resetsAt"] for meter in meters for key in ("primary", "secondary")
                        if (window := object_or_empty(object_or_empty(meter).get(key)))
                        and epoch(window.get("resetsAt")) and type(window.get("usedPercent")) in (int, float)
                        and window["usedPercent"] >= 100), default=None)
        except (ValueError, KeyError, TypeError, AttributeError, OSError, subprocess.SubprocessError):
            pass
    return None
