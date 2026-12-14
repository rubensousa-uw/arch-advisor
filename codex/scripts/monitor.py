"""Local diagnostics. Keep only event types, hashed identifiers and numeric metadata."""
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS hook_events (
  scope TEXT NOT NULL, host TEXT NOT NULL, event TEXT NOT NULL, created REAL NOT NULL,
  version TEXT NOT NULL, difficulty TEXT, role TEXT, context TEXT, task TEXT);
CREATE INDEX IF NOT EXISTS events_scope ON hook_events(scope, created);
CREATE TABLE IF NOT EXISTS active_turns (
  session TEXT PRIMARY KEY, run TEXT, task TEXT, started REAL, offset INTEGER,
  role TEXT, context TEXT, difficulty TEXT, finished REAL);
"""


def version(host):
    root = Path(__file__).resolve().parents[1]
    manifest = root / ".codex-plugin/plugin.json" if host == "codex" else root.parent / ".claude-plugin/plugin.json"
    try:
        # The standalone Codex package does not contain the Claude manifest.
        if host == "claude" and not manifest.is_file():
            config = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home()/".claude"))
            registry = json.loads((config/"plugins/installed_plugins.json").read_text())
            installs = registry["plugins"]["arch-advisor@arch-advisor"]
            return next((p["version"] for p in installs if p.get("scope") == "user"), "unknown")
        return json.loads(manifest.read_text())["version"]
    except (OSError, KeyError, ValueError):
        return "unknown"


def log(db, scope, host, event, now, row=None):
    metadata = [row[k] for k in ("difficulty", "role", "context", "task")] if row else [None]*4
    db.execute("INSERT INTO hook_events VALUES (?,?,?,?,?,?,?,?,?)",
               (scope, host, event, now, version(host), *metadata))


def peer_scopes(db, host, scope, cutoff):
    """The host cannot be inferred from the model provider. Use native hook associations."""
    return [r[0] for r in db.execute("""SELECT scope FROM hook_events
           WHERE scope != ? GROUP BY scope HAVING min(host)=? AND max(host)=?
           AND scope IN (SELECT scope FROM runs WHERE created>=?)""", (scope, host, host, cutoff))]


def iso(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat(timespec="seconds") if stamp else None


def installation(host):
    if host == "codex":
        root = Path(os.environ.get("CODEX_HOME", Path.home()/".codex"))
        marketplace = "arch-advisor-codex"
    else:
        root = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home()/".claude"))
        marketplace = "arch-advisor"
    folder = root / "plugins/cache" / marketplace / "arch-advisor" / version(host)
    script = folder / ("scripts" if host == "codex" else "codex/scripts") / "observe.py"
    return (folder / "hooks/hooks.json").is_file() and script.is_file()


def doctor(path, host, scope):
    """No new DB or runner processes. An installation alone cannot prove hook trust."""
    events, rows, latest_host = [], [], None
    current = version(host)
    if path.is_file():
        db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            db.row_factory = sqlite3.Row
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "hook_events" in tables:
                events = db.execute("SELECT * FROM hook_events WHERE scope=? AND version=? ORDER BY created,rowid",
                                    (scope, current)).fetchall()
                latest_host = db.execute("SELECT max(created) FROM hook_events WHERE host=? AND version=? AND event='recorded'",
                                         (host, current)).fetchone()[0]
            if "runs" in tables:
                rows = [(r[0], json.loads(r[1])) for r in db.execute(
                    "SELECT created,payload FROM runs WHERE scope=? ORDER BY created,rowid", (scope,))]
        finally:
            db.close()

    counts = Counter(e["event"] for e in events)
    def last(name):
        return iso(next((e["created"] for e in reversed(events) if e["event"] == name), None))
    enabled = os.environ.get("ARCH_ADVISOR_TELEMETRY") != "0"
    sources = {}
    for source in ("hook", "cli"):
        runs = [(t, r) for t, r in rows if r.get("usage_source") == source]
        coverage = {k: round(100 * sum(r.get(k) is not None for _, r in runs)/len(runs), 1)
                    if runs else None for k in ("effort", "tokens", "api_cost_usd", "quota_units")}
        if source == "hook":
            for key, known in (("difficulty", lambda r: r.get("difficulty") not in (None, "unknown")),
                               ("technical_result", lambda r: r.get("technical_status") in ("passed", "failed", "recovered")),
                               ("cache_read_tokens", lambda r: r.get("cache_read_tokens") is not None)):
                coverage[key] = round(100 * sum(known(r) for _, r in runs)/len(runs), 1) if runs else None
        sources[source] = dict(runs=len(runs), last_write=iso(runs[-1][0]) if runs else None,
                               coverage_pct=coverage)
    status = "disabled" if not enabled else "no_hook_events"
    if enabled and events:
        status = events[-1]["event"]
    return dict(host=host, version=current, package_in_cache=installation(host),
                db_exists=path.is_file(), status=status, last_submit=last("submitted"),
                last_stop=last("stop"), last_hook_write=last("recorded"),
                last_host_hook_write_any_project=iso(latest_host), events=dict(counts),
                hook_execution="observed" if events else "unconfirmed",
                sources=sources, next_step=None if status in ("recorded", "feedback", "submitted") else (
                    "Collection disabled in this environment" if not enabled else
                    "Check /hooks and trust for this plugin, then run one normal turn in this directory."))


def codex_hooks(workspace):
    """Read hook trust via the CLI protocol. Never persist or modify a trust decision."""
    import subprocess
    from threading import Timer
    with subprocess.Popen(["codex", "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True, cwd=workspace) as process:
        timer = Timer(10, process.kill)
        timer.start()
        try:
            def send(message):
                process.stdin.write(json.dumps(message)+"\n")
                process.stdin.flush()
            send(dict(id=1, method="initialize", params=dict(
                clientInfo=dict(name="arch_advisor_doctor", version="1.0"),
                capabilities=dict(experimentalApi=True))))
            for line in process.stdout:
                response = json.loads(line)
                if response.get("id") == 1:
                    send(dict(method="initialized"))
                    send(dict(id=2, method="hooks/list", params=dict(cwds=[str(workspace.resolve())])))
                if response.get("id") == 2:
                    entries = response["result"]["data"]
                    return [{"event": h["eventName"], "enabled": h["enabled"], "trust": h["trustStatus"]}
                            for entry in entries for h in entry["hooks"]
                            if h.get("pluginId") == "arch-advisor@arch-advisor-codex"]
        finally:
            timer.cancel()
            if process.poll() is None:
                process.kill()
    raise OSError("hooks/list unavailable")


def inspect_clients(workspace, result):
    """Optional live inspection. No prompts, model requests, sign-in or settings changes."""
    import subprocess
    try:
        hooks = codex_hooks(workspace)
        result["codex"]["hooks"] = hooks
        if not {"userPromptSubmit", "stop"}.issubset({h["event"] for h in hooks if h["enabled"]}):
            result["codex"]["next_step"] = "Check that the plugin is installed and its submission and stop hooks are enabled."
        elif any(h["trust"] in ("untrusted", "modified") for h in hooks):
            result["codex"]["next_step"] = "Review Arch Advisor in Codex Settings > Hooks or /hooks."
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        result["codex"]["hooks"] = "unavailable"
    try:
        status = subprocess.run(["claude", "auth", "status", "--json"], cwd=workspace, capture_output=True,
                                text=True, timeout=10)
        logged_in = json.loads(status.stdout)["loggedIn"]
        result["claude"]["authenticated"] = logged_in
        if not logged_in:
            result["claude"]["next_step"] = "Run claude auth login, then submit a normal turn."
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        result["claude"]["authenticated"] = None
