"""Private, inference-free discovery and decisions on both hosts."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "codex/scripts"))
import adaptive as a
import advisor
import catalog
import observe
import recommend as r


def aa(name, score, price):
    return dict(id=name, name=name, slug=name.split()[0],
                evaluations=dict(artificial_analysis_intelligence_index=score),
                artificial_analysis_intelligence_index_cost=dict(cost_per_task=dict(total_cost=price)))


class CatalogTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        env = patch.dict(os.environ, ARCH_ADVISOR_STATE_DIR=str(self.work/"local"),
                         CODEX_HOME=str(self.work/"codex"), CLAUDE_CONFIG_DIR=str(self.work/"claude"),
                         XDG_CONFIG_HOME=str(self.work/"profile"), ARCH_ADVISOR_TELEMETRY="1",
                         ARCH_ADVISOR_REFRESH="1", ARCH_ADVISOR_NESTED="0", ARCH_ADVISOR_TASK_CLASS="general",
                         ARCH_ADVISOR_CONFIG="", ARCH_ADVISOR_CODEX_CONFIG="")
        env.start()
        self.addCleanup(env.stop)
        self.models = dict(codex={"gpt-old": ["high"], "gpt-6.1-terra": ["high"], "gpt-new": ["medium", "ultra"]},
                           claude={"claude-opus-5": ["low"]})
        self.data = dict(data=[aa("gpt-old (High)", 10, 5), aa("gpt-6.1-terra (High)", 20, 4),
                               aa("gpt-new (High)", 10, .01), aa("gpt-new (Medium)", 60, 2),
                               aa("claude-opus-5 (Low)", 60, 1)], intelligence_index_version=5)
        self.target = dict(provider="codex", model="gpt-new", effort="medium")
        for mock in (patch.object(r, "api_key", return_value=("private-key", False)),
                     patch.object(r, "load_aa", return_value=self.data),
                     patch.object(r, "fetch_text", side_effect=r.RecommendationError("offline")),
                     patch("shutil.which", side_effect=lambda name: name),
                     patch.object(catalog, "discover", side_effect=lambda p: (self.models[p], ["hidden"]))):
            mock.start()
            self.addCleanup(mock.stop)
        self.pin()
        self.cache = catalog.refresh()
        self.args = a.build_parser("codex").parse_args(["--cd", str(self.work), "accept", ""])

    def pin(self):
        """Saved lanes from an earlier version, so benchmark proposals have a baseline."""
        (self.work/"codex/arch-advisor").mkdir(parents=True)
        (self.work/"codex/arch-advisor/config.json").write_text(json.dumps(dict(lanes={
            "routine": dict(model="gpt-6.1-terra", effort="high"), "complex": dict(model="gpt-old", effort="high"),
            "second-opinion": dict(codex=dict(model="gpt-old", effort="high"))})))
        lanes = json.loads((ROOT/"config/lanes.json").read_text())
        for name, model in (("routine", "gpt-6.1-terra"), ("complex", "gpt-old"), ("2nd-advisor", "gpt-old")):
            lanes["lanes"][name].update(model=model, default_effort=None)
        lanes["lanes"]["routine"]["efforts"] = ["low", "medium", "high", "ultra"]
        (self.work/"claude/arch-advisor").mkdir(parents=True)
        (self.work/"claude/arch-advisor/lanes.json").write_text(json.dumps(lanes))

    def test_revision_and_refresh_change_id_but_not_notice_or_rejection(self):
        def routine():
            report = a.evaluations(self.work, "codex", "general", notify="session")
            return report["roles"][1], report.get("notices", [])
        old, notices = routine()
        self.assertIn(old, notices)
        a.record(self.work, "codex", dict(old["from"], role="routine", duration_seconds=10, exit_code=0))
        changed, notices = routine()
        self.assertNotEqual(old["id"], changed["id"])
        self.assertFalse(notices)
        catalog.refresh()
        latest, notices = routine()
        self.assertNotEqual(changed["id"], latest["id"])
        self.assertFalse(notices)
        for previous in (old, changed):
            with self.assertRaises(a.AdaptiveError):
                a.accept(self.args, previous["id"])
        self.args.id, self.args.action = latest["id"], "reject"
        a.decide(self.args)
        catalog.refresh()
        rejected, notices = routine()
        self.assertEqual((rejected["id"], rejected["status"], notices), (latest["id"], "rejected", []))
        self.args.action = "reopen"
        a.decide(self.args)
        reopened, notices = routine()
        self.assertIn(reopened, notices)

    def test_resolved_alias_and_common_efforts(self):
        alias = dict(provider="claude", model="opus", effort="low")
        a.change_project(self.work, "codex", "second-opinion", alias)
        result = a.evaluations(self.work, "codex", "general")["roles"][3]
        self.assertEqual(result["reason"], "already_selected")
        self.models["claude"]["claude-opus-6"] = ["low", "persistent"]
        catalog.refresh()
        self.assertEqual(catalog.levels("claude", "opus"), ["low"])
        with self.assertRaises(ValueError):
            catalog.check("claude", "opus", "high")
        a.verify_account(self.args, {"to": dict(self.target, effort=None)})

    def test_failed_client_preserves_new_and_busy_picker(self):
        with patch.object(catalog, "discover", side_effect=[OSError(), (self.models["claude"], [])]):
            partial = catalog.refresh()
        self.assertEqual(partial["new"], [i for i in self.cache["new"] if i["provider"] == "codex"])
        with patch.object(sys.stdin, "isatty", return_value=True), patch.object(sys.stdout, "isatty", return_value=True), \
             patch.object(advisor, "picker", side_effect=["Refresh catalog", "Cancel"]), \
             patch.object(catalog, "refresh", return_value={"refresh_status": "busy"}), patch("builtins.print") as show:
            advisor.configure()
            show.assert_any_call("busy")

    def test_explicit_effort_can_override_stale_default_and_retired_model_can_be_replaced(self):
        a.change_project(self.work, "claude", "routine", self.target)
        command = [str(ROOT/"scripts/run-lane.sh"), "routine", "--cd", ".", "--sandbox", "workspace-write", "--dry-run"]
        self.models["codex"]["gpt-new"] = ["ultra"]
        catalog.refresh()
        self.assertEqual(subprocess.run(command, cwd=self.work, capture_output=True).returncode, 4)
        self.assertEqual(subprocess.run(command+["--effort", "ultra"], cwd=self.work, capture_output=True).returncode, 0)
        del self.models["codex"]["gpt-new"]
        catalog.refresh()
        self.assertNotEqual(subprocess.run(command, cwd=self.work, capture_output=True).returncode, 0)
        self.assertEqual(a.current(self.work, "claude", "routine"), self.target)
        self.assertEqual(a.evaluations(self.work, "claude", "general")["roles"][1]["from"], self.target)
        args = a.build_parser("claude").parse_args(["--cd", str(self.work), "configure"])
        with patch.object(sys.stdin, "isatty", return_value=True), patch.object(sys.stdout, "isatty", return_value=True), \
             patch.object(advisor, "picker", side_effect=["routine", "gpt-old", "high", "Save"]):
            self.assertEqual(a.configure_project(args)["status"], "saved")

    def test_inherited_baseline_and_direct_observations(self):
        for effort in ("high", "low"):
            for _ in range(10):
                row = a.record(self.work, "claude", dict(provider="codex", model="gpt-6.1-terra", role="routine",
                                                       effort=effort, duration_seconds=1, exit_code=0))
                a.feedback(self.work, "claude", row["task_id"], "accepted", "test:1")
        result = a.evaluations(self.work, "claude", "general")["roles"][1]
        self.assertEqual(result["from"]["effort"], "low")
        self.assertEqual(result["reason"], "use_verified_comparison")
        for role, context in (("session", "direct-analysis-python"), ("session", "direct-analysis"),
                              ("routine", "direct-implementation")):
            a.record(self.work, "codex", dict(provider="codex", model="gpt-old", effort="high", role=role,
                     context=context, duration_seconds=1, exit_code=0, usage_source="hook"))
        session, *_, verification = a.evaluations(self.work, "codex", "general")["roles"]
        self.assertEqual(session["context"], "direct-analysis")
        self.assertEqual(session["baseline"]["tasks"], 1)
        self.assertIsNone(verification["from"])

    def test_verified_notice_includes_measured_token_savings(self):
        event = dict(session_id="test", cwd=str(self.work), hook_event_name="UserPromptSubmit",
                     prompt="fix code", model="gpt-old", effort="high", turn_id="first")
        observe.handle("codex", event)
        observe.handle("codex", dict(event, hook_event_name="Stop"))
        decision = dict(action="recommend_change", role="routine", context="direct-implementation",
                        proposal_id="verified", to=self.target, quality_bound=.01, baseline_tasks=10,
                        candidate_tasks=10, per_accepted={"tokens": {"saved": 120}})
        decision["from"] = dict(self.target, model="gpt-old")
        with patch.object(a, "feedback_summary", return_value={"recommendation": decision}):
            notice = observe.handle("codex", dict(event, turn_id="next", prompt="funcionou"))
        self.assertIn("120.0 tokens saved per acceptance", notice)

    def test_higher_benchmark_price(self):
        item = a.evaluations(self.work, "codex", "general")["roles"][1]
        item["reference"]["saving_usd_per_task"] = -.2
        self.assertIn("$0.2000 more", observe.benchmark_notice(item))

    def test_daily_lock_failure_retention_and_availability(self):
        path = catalog.state_dir() / "catalog.json"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn("private-key", path.read_text())
        self.assertEqual(catalog.refresh(force=False), self.cache)
        self.assertEqual(r.load_aa.call_count, 1)
        lock = sqlite3.connect(path.with_suffix(".lock"))
        lock.execute("BEGIN EXCLUSIVE")
        try:
            self.assertEqual(catalog.refresh()["refresh_status"], "busy")
        finally:
            lock.close()
        with patch.object(r, "api_key", side_effect=r.RecommendationError("private-key")):
            failed = catalog.refresh()
        self.assertEqual(failed["benchmark"], self.cache["benchmark"])
        self.assertEqual(failed["status"]["aa"], "key_unavailable")
        self.assertFalse(catalog.eligible(failed))
        self.assertFalse(catalog.due(failed))
        with patch.object(catalog, "discover", side_effect=[subprocess.TimeoutExpired("codex", 1),
                                                            (self.models["claude"], [])]):
            partial = catalog.refresh()
        self.assertEqual(partial["accounts"]["codex"], failed["accounts"]["codex"])
        self.assertEqual([x["option"]["provider"] for x in catalog.eligible(partial)], ["claude"])
        restricted = catalog.refresh(available={"codex": ["gpt-new"]})
        self.assertEqual([x["option"] for x in catalog.eligible(restricted)], [self.target])
        r.save_profile(r.profile_path(), ["claude"])
        self.assertEqual(catalog.eligible(restricted), [])
        with patch("shutil.which", return_value=None):
            self.assertFalse(catalog.eligible(self.cache))

    def test_worker_starts_detached_after_expiry(self):
        with patch("subprocess.Popen") as launch:
            catalog.schedule()
            launch.assert_not_called()
            with patch.object(time, "time", return_value=self.cache["attempt"]+catalog.DAY):
                catalog.schedule()
            self.assertTrue(launch.call_args.kwargs["start_new_session"])
            self.assertEqual(launch.call_args.kwargs["stdin"], subprocess.DEVNULL)
            self.assertEqual(launch.call_args.kwargs["stdout"], subprocess.DEVNULL)

    def test_menus_and_execution_reject_incompatible_efforts(self):
        with patch.object(advisor, "picker", side_effect=["gpt-new", "medium"]) as picker:
            self.assertEqual(advisor.pick_option("Routine", "codex", self.target), self.target)
            self.assertEqual(picker.call_args.args[1], ["inherit", "medium", "ultra"])
        for choice in (dict(self.target, effort="high"), dict(self.target, model="hidden", effort=None),
                       dict(provider="claude", model="opus", effort="high")):
            with self.assertRaises(ValueError):
                catalog.check(**choice)
        for host in ("codex", "claude"):
            a.change_project(self.work, host, "routine", self.target)
            command = ([sys.executable, str(ROOT/"codex/scripts/advisor.py"), "run", "routine", "--cd", "."]
                       if host == "codex" else [str(ROOT/"scripts/run-lane.sh"), "routine", "--cd", ".", "--sandbox", "workspace-write"])
            result = subprocess.run(command+["--dry-run"], cwd=self.work, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("medium", result.stdout)
            self.assertEqual(subprocess.run(command+["--dry-run", "--effort", "high"], cwd=self.work, capture_output=True).returncode, 4)
        config = json.loads((self.work/"claude/arch-advisor/lanes.json").read_text())
        config["lanes"]["routine"]["efforts"] = ["ultra"]
        (self.work/".arch-advisor/lanes.json").write_text(json.dumps(config))
        self.assertNotEqual(subprocess.run(command+["--dry-run"], cwd=self.work, capture_output=True).returncode, 0)

    def test_comparison_decisions_and_undo_both_hosts(self):
        for host in ("codex", "claude"):
            self.args.host = host
            report = a.report(self.work, host, a.build_parser(host), "python")["evaluations"]
            self.assertEqual(len(report["roles"]), 5)
            session, routine, _, review, _ = report["roles"]
            self.assertEqual(review["to"]["provider"], "claude" if host == "codex" else "codex")
            self.assertEqual(routine["to"], self.target)
            self.assertEqual(routine["candidate"]["verified"], 0)
            self.assertIsNone(routine["local_gains"]["quality"])
            self.assertEqual(routine["reference"]["saving_usd_per_task"], 2 if host == "codex" else None)
            self.assertEqual(a.accept(self.args, session["id"])["status"], "accepted-manual")
            self.assertFalse((self.work/".arch-advisor/codex.json").exists())
            self.args.action, self.args.id = "reject", routine["id"]
            self.assertEqual(a.decide(self.args)["status"], "rejected")
            with self.assertRaises(a.AdaptiveError):
                a.accept(self.args, routine["id"])
            self.args.action = "reopen"
            a.decide(self.args)
            a.accept(self.args, routine["id"])
            self.assertEqual(a.current(self.work, host, "routine", "python"), self.target)
            self.assertEqual(a.current(self.work, host, "routine"), routine["from"])
            self.args.action = "undo"
            a.decide(self.args)
            self.assertEqual(a.current(self.work, host, "routine", "python"), routine["from"])

    def test_stale_and_changed_proposals_and_local_regression(self):
        item = a.evaluations(self.work, "codex", "general")["roles"][1]
        with patch.object(time, "time", return_value=item["generated_at"]+catalog.DAY):
            with self.assertRaises(a.AdaptiveError):
                a.accept(self.args, item["id"])
        with patch.object(catalog, "discover", return_value=({"gpt-new": ["ultra"]}, [])):
            with self.assertRaises(a.AdaptiveError):
                a.accept(self.args, item["id"])
        row = a.record(self.work, "codex", dict(self.target, role="routine", duration_seconds=20, exit_code=0))
        a.feedback(self.work, "codex", row["task_id"], "rejected", "test:1")
        with self.assertRaises(a.AdaptiveError):
            a.accept(self.args, item["id"])
        self.assertEqual(a.evaluations(self.work, "codex", "general")["roles"][1]["reason"], "local_regression")

    def test_notice_is_local_deduplicated_and_matches_report(self):
        event = dict(session_id="first", cwd=str(self.work), hook_event_name="UserPromptSubmit", prompt="hello")
        self.assertIn("models chosen from your account", observe.handle("claude", event))
        for host in ("codex", "claude"):
            event = dict(session_id="test", cwd=str(self.work), hook_event_name="UserPromptSubmit", prompt="fix code")
            with patch.object(catalog, "discover", side_effect=AssertionError), patch.object(r, "fetch_json", side_effect=AssertionError):
                for flag, value in (("ARCH_ADVISOR_NESTED", "1"), ("ARCH_ADVISOR_TELEMETRY", "0")):
                    with patch.dict(os.environ, {flag: value}):
                        self.assertIsNone(observe.handle(host, event))
                first = observe.handle(host, event)
                self.assertIn("Evaluate only", first)
                self.assertIsNone(observe.handle(host, event))
                note = observe.handle(host, dict(event, hook_event_name="Stop", model="gpt-old", effort="high"))
                report = a.report(self.work, host, a.build_parser(host))
                self.assertIn(report["evaluations"]["roles"][1]["id"], first)
                self.assertIn(report["categories"][0]["evaluation"]["id"], note)
                self.assertIn("direct-implementation", note)
                self.assertIsNone(observe.handle(host, event))


class DiscoveryTests(unittest.TestCase):
    def test_strict_protocol_and_alias_deduplication(self):
        rows = [dict(resolvedModel="claude-opus-5", supportedEffortLevels=["xhigh", "bogus"],
                     value=alias) for alias in ("opus", "default")]
        response = dict(type="control_response", response=dict(request_id="catalog", response=dict(models=rows)))
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, json.dumps(response))) as cli:
            self.assertEqual(catalog.discover("claude"), ({"claude-opus-5": ["xhigh"]}, []))
            self.assertEqual(json.loads(cli.call_args.kwargs["input"])["request"], {"subtype": "initialize"})
            self.assertEqual(cli.call_args.kwargs["env"]["ARCH_ADVISOR_NESTED"], "1")
            self.assertIn("--no-session-persistence", cli.call_args.args[0])
            self.assertTrue(cli.call_args.kwargs["timeout"])
            self.assertNotIn("ARTIFICIAL_ANALYSIS_API_KEY", cli.call_args.kwargs["env"])
            cli.return_value.stdout = json.dumps(dict(models=[
                dict(slug="hidden", visibility="hide"), dict(slug="--bad", visibility="list"),
                dict(slug="new", visibility="list", supported_reasoning_levels=[{"effort": "persistent"}])]))
            self.assertEqual(catalog.discover("codex"), ({"new": ["persistent"]}, ["hidden"]))
            self.assertEqual(cli.call_args.args[0], ["codex", "debug", "models"])
