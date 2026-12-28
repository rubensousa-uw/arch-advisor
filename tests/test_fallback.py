"""Subscription switches through both packages, with local mock clients only."""
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "codex/scripts"))
import limits
import routing

THREAD = "01a2a478-6a6f-7770-9f9d-e6d4105eeadf"
MOCK = r'''
import json, os, pathlib, signal, subprocess, sys
args = sys.argv[1:]
provider = pathlib.Path(sys.argv[0]).name
root = pathlib.Path(os.environ["MOCK_ROOT"])

def emit(**event):
    print(json.dumps(event), flush=True)

if args == ["app-server"]:
    with (root / "rpc").open("a") as log:
        for method in ("initialize", "initialized", "account/rateLimits/read"):
            request = json.loads(sys.stdin.readline())
            assert request["method"] == method
            print(method, file=log, flush=True)
            if method == "initialize":
                emit(id=request["id"], result={})
            if method == "account/rateLimits/read":
                reset = int(os.environ["MOCK_RESET"])
                emit(id=request["id"], result={"rateLimits": {
                    "primary": {"usedPercent": 100, "resetsAt": reset - 60},
                    "secondary": {"usedPercent": 100, "resetsAt": reset}},
                    "rateLimitsByLimitId": {"other": {"primary": {"usedPercent": 99, "resetsAt": reset + 60}}}})
    sys.stdin.read()
    sys.exit(0)

prompt = sys.stdin.read()
mode = os.environ.get(provider.upper() + "_MODE", "ok")
with (root / "calls").open("a") as log:
    print(json.dumps(dict(provider=provider, argv=args, prompt=prompt, cwd=os.getcwd(),
                          permissions=os.getenv("OPENCODE_CONFIG_CONTENT"))), file=log)

if mode == "wait":
    def terminated(sig, _):
        (root / "parent-terminated").touch()
        child.wait(timeout=2)
        sys.exit(0)
    signal.signal(signal.SIGTERM, terminated)
    child = subprocess.Popen([sys.executable, "-c", """import pathlib, signal, sys
root = pathlib.Path(sys.argv[1])
def terminated(sig, _):
    (root / 'child-terminated').touch()
    sys.exit(0)
signal.signal(signal.SIGTERM, terminated)
(root / 'ready').touch()
signal.pause()
""", str(root)])
    signal.pause()

limit = "You've hit your usage limit"
if mode == "partial":
    pathlib.Path("tracked").write_text("changed by the first client")
    mode = "limit"
if mode == "429":
    emit(type="error", message="HTTP 429: temporary rate limit")
    sys.exit(9)
if mode == "auth":
    emit(type="error", error={"message": "Authentication required"})
    sys.exit(7)
if provider == "codex":
    emit(type="thread.started", thread_id="mock-thread")
    emit(type="turn.completed", usage={"input_tokens": 10, "output_tokens": 2, "cached_input_tokens": 1})
    if mode == "limit":
        emit(type="turn.failed", error={"message": limit})
        sys.exit(9)
    if mode == "answer":
        emit(type="item.completed", item={"type": "agent_message", "text": limit})
    if "--output-last-message" in args:
        answer = limit if mode == "answer" else "Advice from Codex"
        pathlib.Path(args[args.index("--output-last-message") + 1]).write_text(answer)
elif provider == "claude":
    emit(type="result", subtype="error" if mode == "limit" else "success", is_error=mode == "limit",
         result="You’ve hit your session limit|" + os.environ["MOCK_RESET"] if mode == "limit" else "Advice from Claude",
         usage={"input_tokens": 5, "output_tokens": 3, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0})
else:
    if mode == "limit":
        emit(type="error", error={"type": "provider.go-limit"})
        sys.exit(9)
    for answer in ("Earlier step", "Advice from OpenCode"):
        emit(type="step_start")
        emit(type="text", part={"text": answer})
        emit(type="step_finish", part={"tokens": {"input": 1, "output": 2, "reasoning": 3,
                                                 "cache": {"read": 4, "write": 5}}, "cost": 99})
'''


class FallbackTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.work = self.root / "work space"
        self.work.mkdir()
        self.state = self.root / "state"
        self.home = self.root / "home"
        self.home.mkdir()
        for utility in ("jq", "git", "dirname", "mktemp", "cat", "sed", "tail", "tr", "rm", "cut"):
            (self.bin / utility).symlink_to(shutil.which(utility))
        (self.bin / "python3").symlink_to(sys.executable)
        for provider in limits.PROVIDERS:
            executable = self.bin / provider
            executable.write_text(f"#!{sys.executable}\n" + MOCK)
            executable.chmod(0o700)
        self.env = dict(os.environ, HOME=str(self.home), PATH=str(self.bin), CODEX_HOME=str(self.root / "codex"),
                        CLAUDE_CONFIG_DIR=str(self.root / "claude"), ARCH_ADVISOR_STATE_DIR=str(self.state),
                        XDG_CONFIG_HOME=str(self.root / "xdg"), ARCH_ADVISOR_REFRESH="0", ARCH_ADVISOR_CONFIG="",
                        ARCH_ADVISOR_CODEX_CONFIG="", ARCH_ADVISOR_TASK_ID="", ARCH_ADVISOR_TASK_CLASS="general",
                        ARCH_ADVISOR_DIFFICULTY="standard", ARCH_ADVISOR_TELEMETRY="1", ARCH_ADVISOR_ROUTING="1",
                        ARCH_ADVISOR_NESTED="0", MOCK_ROOT=str(self.root),
                        MOCK_RESET=str(int(time.time()) + 7200), CODEX_MODE="ok", CLAUDE_MODE="ok", OPENCODE_MODE="ok",
                        GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        self.git("init", "-q")
        (self.work / "tracked").write_text("initial")
        self.git("add", "tracked")
        self.git("-c", "user.name=Mock", "-c", "user.email=mock@example.invalid", "commit", "-qm", "Initial")
        self.selection()

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.work, env=self.env, check=True, capture_output=True)

    def write(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value))

    def selection(self, subscribed=("codex", "claude", "opencode"), go_first=False, below=False,
                  review_model="reviewer", same_writer=False):
        self.write(self.root / "xdg/arch-advisor/recommendations.json", {"providers": list(subscribed)})

        def choice(provider, model, effort, cost=1.0, weak=False):
            return dict(provider=provider, model=model, effort=effort, score=60, cost_per_task_usd=cost,
                        index="general", floor=55, below=weak)

        roles = {"routine": choice("codex", "coder", "medium", .1),
                 "complex": choice("codex", "coder", "medium", .1),
                 "second-opinion": choice("codex", review_model, "medium", .1),
                 "second-opinion-claude": choice("claude", "critic", "low")}
        alternates = {}
        for role in ("routine", "complex", "second-opinion"):
            claude = "critic" if role == "second-opinion" and not same_writer else "writer"
            alternates[role] = [choice("claude", claude, "low", 1.0, below),
                                choice("opencode", "go-model", None if go_first else "high",
                                       .6 if go_first else 1.5, below)]
        self.write(self.state / "selection.json", dict(version=1, known=[], roles=roles, alternates=alternates))

    def runner(self, host, role="routine"):
        if host == "claude":
            command = [str(ROOT / "scripts/second-advisor.sh")] if role == "second-opinion" else [
                str(ROOT / "scripts/run-lane.sh"), role, "--sandbox", "workspace-write",
                "--output-last-message", str(self.root / "final")]
        else:
            command = [sys.executable, str(ROOT / "codex/scripts/advisor.py")]
            command += ["opinion"] if role == "second-opinion" else ["run", role]
        return [*command, "--cd", str(self.work)]

    def invoke(self, host, role="routine", *args, **env):
        return subprocess.run([*self.runner(host, role), *args], cwd=self.work, env={**self.env, **env},
                              input="Task specification", text=True, capture_output=True, timeout=15)

    def calls(self):
        path = self.root / "calls"
        rows = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        path.unlink(missing_ok=True)
        return rows

    def block(self, *providers):
        self.write(self.state / "limits.json", {p: dict(until=int(self.env["MOCK_RESET"]), seen=time.time()) for p in providers})

    def test_both_runners_switch_to_claude_and_report_the_actual_attempt(self):
        for host in ("claude", "codex"):
            with self.subTest(host=host):
                self.block()
                (self.root / "rpc").unlink(missing_ok=True)
                result = self.invoke(host, CODEX_MODE="limit")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                first, second = self.calls()
                self.assertEqual([first["provider"], second["provider"]], ["codex", "claude"])
                args = second["argv"]
                for key, value in (("--tools", "Read,Grep,Glob,Edit,Write"), ("--allowedTools", "Read,Grep,Glob"),
                                   ("--permission-mode", "acceptEdits"), ("--permission-prompts", "none"),
                                   ("--model", "writer"), ("--effort", "low")):
                    self.assertEqual(args[args.index(key) + 1], value)
                self.assertIn("--safe-mode", args)
                self.assertIn("--restricted", args)
                for phrase in ("Task specification", "CLAUDE.md and AGENTS.md", "commands the caller should run"):
                    self.assertIn(phrase, second["prompt"])
                self.assertNotIn("Partial changes may be", second["prompt"])
                self.assertIn("PARTIAL_CHANGES: no", result.stderr)
                self.assertIn("LANE_RAN: claude writer effort low", result.stderr)
                if host == "codex":
                    self.assertIn("LANE_PROVIDER: claude\nLANE_MODEL: writer", result.stdout)
                    self.assertNotIn("CODEX_THREAD_ID:", result.stdout)
                else:
                    self.assertEqual((self.root / "final").read_text(), "Advice from Claude")
                self.assertEqual((self.root / "rpc").read_text().splitlines(),
                                 ["initialize", "initialized", "account/rateLimits/read"])
                state = self.state / "limits.json"
                self.assertEqual(json.loads(state.read_text())["codex"]["until"], int(self.env["MOCK_RESET"]))
                self.assertEqual(stat.S_IMODE(state.stat().st_mode), 0o600)
        with closing(sqlite3.connect(self.state / "history.sqlite3")) as db:
            rows = [json.loads(row[0]) for row in db.execute("SELECT payload FROM runs ORDER BY rowid")]
        self.assertEqual([(r["provider"], r["model"], r["exit_code"], r["tokens"]) for r in rows],
                         [("codex", "coder", 9, 12), ("claude", "writer", 0, 8)] * 2)
        for first, second in zip(rows[::2], rows[1::2]):
            self.assertEqual(first["task_id"], second["task_id"])

    def test_recorded_exhaustion_and_unsubscribed_codex_are_skipped(self):
        for host in ("claude", "codex"):
            self.block("codex")
            dry = self.invoke(host, "routine", "--dry-run")
            self.assertEqual(dry.returncode, 0, dry.stderr)
            self.assertIn("writer", dry.stdout)
            self.assertEqual(self.calls(), [])
            result = self.invoke(host)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual([r["provider"] for r in self.calls()], ["claude"])
        self.assertFalse((self.root / "rpc").exists())
        self.block()
        self.selection(subscribed=("claude",))
        (self.bin / "codex").unlink()
        for host in ("claude", "codex"):
            result = self.invoke(host)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual([r["provider"] for r in self.calls()], ["claude"])

    def test_ordinary_failure_and_limit_phrase_in_answer_or_file_do_not_switch(self):
        (self.work / "tracked").write_text("You've hit your usage limit")
        for host in ("claude", "codex"):
            for mode, code in (("429", 9), ("answer", 0), ("ok", 0)):
                with self.subTest(host=host, mode=mode):
                    result = self.invoke(host, CODEX_MODE=mode)
                    self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                    self.assertEqual([r["provider"] for r in self.calls()], ["codex"])
                    self.assertNotIn("SUBSCRIPTION_EXHAUSTED:", result.stderr)
        self.assertFalse((self.root / "rpc").exists())

    def test_a_missing_or_logged_out_alternate_stops_the_run(self):
        self.block("codex")
        for host in ("claude", "codex"):
            result = self.invoke(host, CLAUDE_MODE="auth")
            self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
            self.assertEqual([r["provider"] for r in self.calls()], ["claude"])
        (self.bin / "claude").unlink()
        for host in ("claude", "codex"):
            result = self.invoke(host)
            self.assertEqual(result.returncode, 127, result.stdout + result.stderr)
            self.assertIn("No such file", result.stderr)
            self.assertEqual(self.calls(), [])

    def test_all_exhausted_and_strict_quality_floor(self):
        for host in ("claude", "codex"):
            self.selection()
            self.block()
            result = self.invoke(host, CODEX_MODE="limit", CLAUDE_MODE="limit", OPENCODE_MODE="limit")
            self.assertEqual(result.returncode, 75, result.stdout + result.stderr)
            self.assertEqual([r["provider"] for r in self.calls()], ["codex", "claude", "opencode"])
            for provider in limits.PROVIDERS:
                self.assertIn(provider + " until", result.stdout + result.stderr)
            result = self.invoke(host)
            self.assertEqual(result.returncode, 75, result.stdout + result.stderr)
            self.assertEqual(self.calls(), [])
            self.selection(below=True)
            for role in ("complex", "second-opinion"):
                self.block()
                result = self.invoke(host, role, CODEX_MODE="limit")
                self.assertEqual(result.returncode, 75, result.stdout + result.stderr)
                self.assertIn("no remaining subscription reaches the quality floor", (result.stdout + result.stderr).lower())
                self.assertEqual([r["provider"] for r in self.calls()], ["codex"])
            self.block("codex")
            result = self.invoke(host)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("(below the usual quality floor)", result.stderr)
            self.assertEqual([r["provider"] for r in self.calls()], ["claude"])

    def test_pins_explicit_effort_and_resume(self):
        project = self.work / ".arch-advisor"
        shell_config = json.loads((ROOT / "config/lanes.json").read_text())
        shell_config["lanes"]["routine"].update(model="pinned", default_effort="medium")
        self.write(project / "lanes.json", shell_config)
        self.write(project / "codex.json", {"lanes": {"routine": {"model": "pinned", "effort": "medium"}}})
        for host in ("claude", "codex"):
            self.block()
            result = self.invoke(host, CODEX_MODE="limit")
            self.assertEqual(result.returncode, 75, result.stdout + result.stderr)
            self.assertIn("lane is pinned", result.stdout + result.stderr)
            first, = self.calls()
            self.assertIn("pinned", first["argv"])
            self.assertEqual(self.invoke(host).returncode, 75)
            self.assertEqual(self.calls(), [])
        (project / "lanes.json").unlink()
        (project / "codex.json").unlink()
        rollout = self.root / "codex/sessions/2026/12/28" / f"rollout-x-{THREAD}.jsonl"
        rollout.parent.mkdir(parents=True)
        rollout.write_text(json.dumps(dict(type="turn_context", payload=dict(model="thread", effort="medium", cwd=str(self.work)))))
        for host in ("claude", "codex"):
            self.block()
            result = self.invoke(host, "routine", "--effort", "high", CODEX_MODE="limit")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual([r["provider"] for r in self.calls()], ["codex", "claude"])
            self.block("codex")
            result = self.invoke(host, "routine", "--resume", THREAD)
            self.assertEqual(result.returncode, 75, result.stdout + result.stderr)
            self.assertIn("thread belongs to this client", result.stdout + result.stderr)
            self.assertIn("full specification", result.stdout + result.stderr)
            self.assertEqual(self.calls(), [])
            self.block()
            result = self.invoke(host, "routine", "--resume", THREAD, CODEX_MODE="limit")
            self.assertEqual(result.returncode, 75, result.stdout + result.stderr)
            first, = self.calls()
            self.assertEqual(first["argv"][-3:], ["resume", THREAD, "-"])

    def test_partial_changes_reach_the_next_prompt(self):
        for host in ("claude", "codex"):
            self.block()
            (self.work / "tracked").write_text("already dirty")
            result = self.invoke(host, CODEX_MODE="partial")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("PARTIAL_CHANGES: yes", result.stderr)
            _, alternate = self.calls()
            self.assertIn("Partial changes may be in the workspace", alternate["prompt"])
            self.assertIn("Do not start over blindly", alternate["prompt"])

    def test_changes_to_an_untracked_file_are_noticed(self):
        (self.work / ".gitignore").write_text("")
        self.git("rm", "-q", "--cached", "tracked")
        for host in ("claude", "codex"):
            self.block()
            (self.work / "tracked").write_text("not tracked any more")
            self.assertIn("PARTIAL_CHANGES: yes", self.invoke(host, CODEX_MODE="partial").stderr)

    def test_one_subscription_without_any_choice_uses_its_own_default(self):
        self.selection(subscribed=("claude",))
        (self.state / "selection.json").unlink()
        for host in ("claude", "codex"):
            for role in ("routine", "second-opinion"):
                result = self.invoke(host, role)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                call, = self.calls()
                self.assertEqual(call["provider"], "claude")
                self.assertNotIn("--model", call["argv"])
        with patch.dict(os.environ, self.env):
            self.assertIn("no codex subscription; claude default model", routing.lane("claude", self.work, "routine"))

    def test_only_opencode_with_an_explicit_effort_never_starts_codex(self):
        self.selection(subscribed=("opencode",))
        for host in ("claude", "codex"):
            result = self.invoke(host, "routine", "--effort", "high")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual([r["provider"] for r in self.calls()], ["opencode"])

    def test_own_client_below_the_floor_runs_and_says_so(self):
        self.selection(subscribed=("codex",))
        data = json.loads((self.state / "selection.json").read_text())
        data["alternates"]["second-opinion-complex"] = [dict(data["roles"]["second-opinion"], below=True)]
        self.write(self.state / "selection.json", data)
        result = self.invoke("claude", "second-opinion", ARCH_ADVISOR_DIFFICULTY="complex")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("LANE_RAN: codex reviewer effort medium (below the usual quality floor)", result.stderr)

    def test_client_that_ignores_the_timer_is_stopped(self):
        import advisor
        started = time.monotonic()
        code, *_, status = advisor.execute([sys.executable, "-c", "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"],
                                           self.work, "", 1)
        self.assertEqual((code, status), (124, "timeout"))
        self.assertLess(time.monotonic() - started, 10)

    def test_reviewer_is_reordered_behind_the_last_writer_and_may_still_run(self):
        self.selection(review_model="coder")
        for host in ("claude", "codex"):
            self.block()
            self.assertEqual(self.invoke(host).returncode, 0)
            self.calls()
            result = self.invoke(host, "second-opinion")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            call, = self.calls()
            self.assertEqual(call["provider"], "claude")
            self.assertEqual(call["argv"][call["argv"].index("--tools") + 1], "Read,Grep,Glob")
            self.assertNotIn("REVIEWER_IS_WRITER", result.stderr)
            self.assertIn("critic", result.stdout)
            self.selection(subscribed=("codex",), review_model="coder")
            result = self.invoke(host, "second-opinion")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual([r["provider"] for r in self.calls()], ["codex"])
            self.assertIn("REVIEWER_IS_WRITER: yes", result.stderr)
            self.selection(review_model="coder")

    def test_codex_package_prefers_claude_for_explicit_claude_review(self):
        result = self.invoke("codex", "second-opinion", "--provider", "claude", CLAUDE_MODE="limit")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([r["provider"] for r in self.calls()], ["claude", "codex"])
        self.assertIn("LANE_PROVIDER: codex\nLANE_MODEL: reviewer", result.stdout)
        self.assertIn("SUBSCRIPTION_EXHAUSTED: claude until", result.stderr)
        self.assertEqual(json.loads((self.state / "limits.json").read_text())["claude"]["until"], int(self.env["MOCK_RESET"]))

    def test_smoke_stays_with_its_client(self):
        self.block("codex")
        for command in ([str(ROOT / "scripts/smoke.sh"), "routine"],
                        [sys.executable, str(ROOT / "codex/scripts/advisor.py"), "smoke", "routine"]):
            result = subprocess.run([*command, "--cd", str(self.work)], env=self.env,
                                    capture_output=True, text=True, timeout=15)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("smoke check is specific to this client", result.stdout + result.stderr)
            self.assertEqual(self.calls(), [])

    def test_opencode_uses_exact_permissions_final_step_and_numeric_usage(self):
        self.selection(go_first=True)
        for host in ("claude", "codex"):
            self.block("codex")
            result = self.invoke(host, "routine", "--effort", "medium")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            call, = self.calls()
            self.assertEqual(call["provider"], "opencode")
            self.assertEqual(call["argv"], ["run", "--standalone", "--format", "json", "--archived", "--title",
                                            "arch-advisor routine", "-m", "opencode-go/go-model"])
            self.assertEqual(call["cwd"], str(self.work))
            self.assertEqual(json.loads(call["permissions"]), {"permissions": [
                {"action": action, "effect": effect, "resource": "*"} for action, effect in
                (("*", "deny"), ("read", "allow"), ("glob", "allow"), ("grep", "allow"),
                 ("edit", "allow"), ("external_directory", "deny"))]})
            self.assertIn("dropping explicit effort medium", result.stderr)
            if host == "codex":
                self.assertIn("ORIGINAL RESPONSE:\nAdvice from OpenCode", result.stdout)
                self.assertNotIn("Earlier step", result.stdout)
            else:
                self.assertEqual((self.root / "final").read_text(), "Advice from OpenCode")
            with closing(sqlite3.connect(self.state / "history.sqlite3")) as db:
                row = json.loads(db.execute("SELECT payload FROM runs ORDER BY rowid DESC LIMIT 1").fetchone()[0])
            self.assertEqual((row["provider"], row["tokens"], row["api_cost_usd"]), ("opencode", 30, None))
        self.block("codex", "claude")
        for host in ("claude", "codex"):
            result = self.invoke(host, "second-opinion")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            call, = self.calls()
            self.assertEqual(call["provider"], "opencode")
            self.assertNotIn("edit", [row["action"] for row in json.loads(call["permissions"])["permissions"]])
            self.assertIn("Advice from OpenCode", result.stdout)

    def test_sigterm_reaches_the_alternate_process_group(self):
        self.block("codex")
        for host in ("claude", "codex"):
            for name in ("ready", "parent-terminated", "child-terminated"):
                (self.root / name).unlink(missing_ok=True)
            process = subprocess.Popen(self.runner(host), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, cwd=self.work, env={**self.env, "CLAUDE_MODE": "wait"})
            try:
                process.stdin.write(b"specification")
                process.stdin.close()
                process.stdin = None
                deadline = time.monotonic() + 6
                while not (self.root / "ready").exists() and time.monotonic() < deadline and process.poll() is None:
                    time.sleep(.02)
                self.assertTrue((self.root / "ready").exists())
                process.send_signal(signal.SIGTERM)
                output, errors = process.communicate(timeout=6)
                self.assertEqual(process.returncode, 143, (output, errors))
                self.assertTrue((self.root / "parent-terminated").exists())
                self.assertTrue((self.root / "child-terminated").exists())
            finally:
                if process.poll() is None:
                    process.kill()
                    process.communicate()
            self.calls()

    def test_expiry_damage_hint_and_manual_clear(self):
        self.write(self.state / "limits.json", {"codex": {"until": time.time() - 10, "seen": time.time() - 20}})
        with patch.dict(os.environ, self.env):
            self.assertEqual(limits.exhausted(), ())
        for host in ("claude", "codex"):
            (self.state / "limits.json").write_bytes(b"\xff damaged")
            result = self.invoke(host)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual([r["provider"] for r in self.calls()], ["codex"])
        self.block("codex")
        with patch.dict(os.environ, self.env), patch("subprocess.Popen", side_effect=AssertionError("routing spawned a process")):
            for host in ("claude", "codex"):
                hint = routing.hint(host, dict(hook_event_name="UserPromptSubmit", cwd=str(self.work),
                                               prompt="Implement a new export feature in this repository."))
                self.assertIn("codex is exhausted until", hint)
                self.assertIn("claude writer, effort low", hint)
        command = [sys.executable, str(ROOT / "codex/scripts/adaptive.py"), "models"]
        table = subprocess.run([*command, "--table"], env=self.env, text=True, capture_output=True, check=True)
        self.assertIn("codex is exhausted until", table.stdout)
        subprocess.run([*command, "--available-again", "codex"], env=self.env, capture_output=True, check=True)
        with patch.dict(os.environ, self.env):
            self.assertEqual(limits.exhausted(), ())

    def test_writer_history_keeps_latest_fifty_by_resolved_workspace(self):
        with patch.dict(os.environ, self.env):
            for index in range(50):
                limits.record_writer(self.work / str(index), "codex", "writer")
            limits.record_writer(self.work / "nested/../0", "claude", "new-writer")
            limits.record_writer(self.work / "50", "opencode", "last-writer")
            self.assertEqual(limits.writer(self.work / "0"), "claude/new-writer")
            self.assertIsNone(limits.writer(self.work / "1"))
            self.assertEqual(len(limits.read()["writers"]), 50)

    def test_detection_is_structured(self):
        def detect(provider, event, code=1):
            return limits.detect(provider, json.dumps(event), code)
        for phrase in ("hit your usage limit", "usage limit exceeded", "usage_limit_reached", "credits_depleted"):
            self.assertTrue(detect("codex", dict(type="error", message=phrase)))
            self.assertFalse(detect("codex", dict(type="error", message=phrase), 0))
            self.assertFalse(detect("codex", dict(type="item.completed", item={"text": phrase})))
        for phrase in ("You've hit your limit", "You’ve hit your session limit", "usage limit reached",
                       "Out of extra usage", "Out of usage credits|2345678901", "You're out of extra usage · resets 3pm",
                       "You’re out of usage credits", "Your organization is out of usage credits",
                       "Claude AI usage limit reached|2345678901"):
            self.assertTrue(detect("claude", dict(type="result", is_error=True, result=phrase), 0))
            self.assertFalse(detect("claude", dict(type="result", is_error=False, result=phrase)))
            self.assertFalse(detect("claude", dict(type="result", is_error=True, result="Report: " + phrase)))
        for phrase in ("You've hit your fast limit", "You've hit your channel's monthly spend limit"):
            self.assertFalse(detect("claude", dict(type="result", is_error=True, result=phrase)))
        for error in ({"type": "provider.go-limit"}, {"type": "provider.free-limit"}, {"message": "Usage limit reached"}):
            self.assertTrue(detect("opencode", dict(type="error", error=error), 0))
            self.assertFalse(detect("opencode", dict(type="text", part={"text": json.dumps(error)})))
        for provider in limits.PROVIDERS:
            for phrase in ("HTTP 429 rate limit", "overloaded", "network error", "auth error", "unknown model"):
                self.assertFalse(detect(provider, dict(type="error", error={"message": phrase}, message=phrase)))
        with patch.object(limits, "codex_limits", side_effect=ValueError):
            self.assertIsNone(limits.reset_time("codex", "usage limit reached"))
        with patch.dict(os.environ, self.env):
            before = time.time()
            until = limits.record("codex")
            self.assertGreaterEqual(until, before + 3600)
            self.assertLessEqual(until, time.time() + 3600)


if __name__ == "__main__":
    unittest.main()
