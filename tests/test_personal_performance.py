"""Regression cases for native collection and comparisons. No live inference."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"codex/scripts"))
import adaptive as a
import monitor
import observe


class PerformanceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        env = patch.dict(os.environ, ARCH_ADVISOR_STATE_DIR=str(self.work/"local"),
                         CODEX_HOME=str(self.work/"codex"), CLAUDE_CONFIG_DIR=str(self.work/"claude"),
                         XDG_CONFIG_HOME=str(self.work/"profile"), ARCH_ADVISOR_TELEMETRY="1",
                         ARCH_ADVISOR_DIFFICULTY="", ARCH_ADVISOR_NESTED="0")
        env.start()
        self.addCleanup(env.stop)
        self.scope = a.scope_id(self.work, "codex")
        self.parser = a.build_parser("codex")

    def record(self, model, effort, duration, level="standard", outcome="accepted", **extra):
        data = dict(role="routine", context="direct-implementation", model=model, effort=effort,
                    provider="codex", difficulty=level, duration_seconds=duration, exit_code=0,
                    usage_source="hook")
        row = a.record(self.work, "codex", {**data, **extra})
        if outcome:
            a.feedback(self.work, "codex", row["task_id"], outcome, "test:regression")
        return row

    def report(self):
        group, = a.report(self.work, "codex", self.parser)["categories"]
        return group

    def history(self):
        with a.connect() as db:
            return a.tasks(db, self.scope, 30)[0]

    def test_stratification_blocks_simpson_reversal_in_verified_and_timing_advice(self):
        for model, effort, easy, times in (("B", "medium", 90, [12, 110]), ("A", "high", 10, [10, 100])):
            for i in range(100):
                text = "corrige uma gralha" if i < easy else "corrige o deadlock na fila de jobs"
                role, context = observe.classify(text)
                self.assertEqual((role, context), ("routine", "direct-implementation"))
                self.record(model, effort, times[int(i >= easy)], observe.difficulty(text, role), outcome=None)
        history = self.history()
        timing = a.timing_review(history)
        self.assertNotIn("to", timing)
        self.assertEqual(timing["comparisons"][0]["blocked"], "direction_reversal")
        for r in history:
            a.feedback(self.work, "codex", r["task_id"], "accepted", "test:simulation")
        group = self.report()
        comparison, = group["comparisons"]
        self.assertEqual(comparison["weights"], {"complex":.5,"simple":.5})
        self.assertAlmostEqual(comparison["raw_saving"], 69.2)
        self.assertEqual(comparison["adjusted_saving"], -6)
        self.assertEqual(comparison["blocked"], "direction_reversal")
        self.assertEqual(group["suggestions"], [])
        self.assertEqual(len(group["segments"]), 4)

    def test_missing_difficulty_overlap_never_promotes(self):
        for _ in range(40):
            self.record("B", "low", 1, "simple")
            self.record("A", "low", 20, "complex")
        result = self.report()
        self.assertFalse(result["ready_to_compare"])
        self.assertEqual(result["comparisons"][0]["blocked"], "insufficient_difficulty_coverage")
        self.assertEqual(result["recommendation"]["action"], "collect")

    def test_explicit_difficulty_and_unknown(self):
        self.assertEqual(observe.difficulty("olá", "session"), "unknown")
        with patch.dict(os.environ, ARCH_ADVISOR_DIFFICULTY="simple"):
            self.assertEqual(observe.difficulty("corrige deadlock", "complex"), "simple")
        with self.assertRaises(a.AdaptiveError):
            self.record("A", "high", 1, "unbounded prompt")

    def test_effort_priority_and_cost_breakdown(self):
        # Four eligible options require more than 40 perfect results for the adjusted bound.
        for _ in range(50):
            self.record("A", "medium", 4, api_cost_usd=.5, tokens=700)
            self.record("B", "high", 3, api_cost_usd=.4, tokens=400)
            self.record("C", "low", 2, api_cost_usd=.2, tokens=200)
            self.record("A", "high", 10, api_cost_usd=1, tokens=1000)
        group = self.report()
        self.assertEqual({item["axis"] for item in group["suggestions"]}, {"effort","model","combination"})
        choice = group["recommendation"]
        self.assertEqual(choice["axis"], "effort")
        self.assertEqual(choice["per_accepted"]["api_cost_usd"]["saved"], .5)
        self.assertEqual(choice["per_accepted"]["tokens"]["saved"], 300)
        self.assertNotIn("quota_units", choice["per_accepted"])

    def test_first_pass_regression_prevents_change(self):
        for _ in range(40):
            row = self.record("B","high",1,outcome=None)
            self.record("B","high",1,task_id=row["task_id"])
            self.record("A","high",20)
        report = self.report()
        self.assertEqual(report["comparisons"][0]["blocked"], "quality_or_first_pass_regression")
        self.assertEqual(report["suggestions"], [])

    def test_retry_cost_coverage_and_nearest_rank(self):
        r = self.record("A", "high", 1, outcome=None, api_cost_usd=.25, exit_code=1)
        self.record("B", "low", 2, task_id=r["task_id"], api_cost_usd=.75)
        self.record("A", "high", 30, outcome="rejected", api_cost_usd=1)
        self.record("A", "high", 5, outcome=None, exit_code=130)
        segment, = self.report()["segments"]
        self.assertEqual((segment["first_pass_accepted"], segment["accepted_after_retry"]), (0,1))
        self.assertEqual((segment["technical_failures"], segment["interruptions"], segment["escalations"]), (1,1,1))
        self.assertEqual((segment["median_seconds"],segment["p90_seconds"]), (5,30))
        self.assertEqual(segment["evidence_types"], {"test":2})
        cost = segment["resources"]["api_cost_usd"]
        self.assertEqual((cost["per_accepted"],cost["coverage"],cost["total"]), (2,2/3,None))
        self.assertIsNone(segment["resources"]["quota_units"]["per_accepted"])

    def test_doctor_and_correction_are_private_and_deduplicated(self):
        path = self.work/"codex/sessions/redacted.jsonl"
        path.parent.mkdir(parents=True)
        path.touch()
        store = a.state_dir()/"history.sqlite3"
        self.assertFalse(monitor.doctor(store, "codex", self.scope)["db_exists"])
        self.assertFalse(store.exists())
        for i, prompt in enumerate(("corrige uma gralha private-phrase", "tenta de novo", "funcionou")):
            event = dict(session_id="private-id", turn_id=str(i), cwd=str(self.work), transcript_path=str(path),
                         hook_event_name="UserPromptSubmit", prompt=prompt)
            observe.handle("codex", event)
            with path.open("a") as stream:
                print(json.dumps(dict(type="turn_context",payload=dict(turn_id=str(i),model="A",effort="low"))),file=stream)
                print(json.dumps(dict(type="token_usage_record",payload=dict(turn_id=str(i),
                    turn_token_usage=dict(input_tokens=8,cached_input_tokens=5,output_tokens=2,total_tokens=10)))),file=stream)
            for _ in range(2):
                observe.handle("codex", dict(event, hook_event_name="Stop"))
        row, = self.history()
        self.assertEqual((row["difficulty"], row["attempts"], row["outcome"]), ("simple",2,"accepted"))
        self.assertEqual((row["tokens"],row["input_tokens"],row["cache_read_tokens"]), (20,16,10))
        health = monitor.doctor(store, "codex", self.scope)
        self.assertEqual(health["events"]["recorded"],2)
        self.assertEqual(health["events"]["correction"],1)
        self.assertEqual(health["sources"]["hook"]["coverage_pct"]["effort"],100)
        self.assertNotIn(b"private-",store.read_bytes())

    def test_host_failures_do_not_become_quality_labels(self):
        for host, kind, expected in (("claude","StopFailure","technical_failure"),("codex","Interrupt","interrupted")):
            event = dict(session_id="session",cwd=str(self.work),prompt="testa",hook_event_name="UserPromptSubmit")
            observe.handle(host,event)
            observe.handle(host,dict(event,hook_event_name=kind))
            result = monitor.doctor(a.state_dir()/"history.sqlite3",host,a.scope_id(self.work,host))
            self.assertEqual(result["events"][expected],1)
            item, = a.report(self.work, host, self.parser)["excluded_turns"]
            self.assertEqual((item["event"], item["role"], item["turns"]), (expected, "verification", 1))
            self.assertIsNone(result["last_hook_write"])
            self.assertEqual(result["sources"]["hook"]["runs"],0)

    def test_codex_only_package_reads_claude_registry_for_doctor(self):
        registry = self.work/"claude/plugins/installed_plugins.json"
        registry.parent.mkdir(parents=True)
        registry.write_text(json.dumps({"plugins":{"arch-advisor@arch-advisor":[{"scope":"user","version":"6.7.0"}]}}))
        with patch.object(monitor, "__file__", str(self.work/"standalone/scripts/monitor.py")):
            self.assertEqual(monitor.version("claude"),"6.7.0")

    @unittest.skipUnless(shutil.which("codex") and os.environ.get("TEST_CODEX_HOOKS") == "1",
                         "Opt in with TEST_CODEX_HOOKS=1 using the local Codex CLI")
    def test_codex_discovers_bundled_hooks_in_a_fresh_home(self):
        # No auth, trusted hashes, model requests or changes to the user's real installation.
        (self.work/"codex").mkdir()
        for args in (["marketplace", "add", str(ROOT)], ["add", "arch-advisor@arch-advisor-codex"]):
            subprocess.run(["codex","plugin",*args,"--json"], cwd=self.work, check=True, capture_output=True)
        hooks = monitor.codex_hooks(self.work)
        self.assertEqual(sorted(h["event"] for h in hooks), ["interrupt","stop","userPromptSubmit"])
        self.assertTrue(all(h["trust"] == "untrusted" for h in hooks))


if __name__ == "__main__":
    unittest.main()
