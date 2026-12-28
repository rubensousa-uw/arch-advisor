"""Subscription discovery, routing choices, and profile updates without live services."""
import contextlib
import io
import json
import os
import subprocess
import time
from unittest.mock import patch

from tests import test_autoselect as f
from tests.test_catalog import aa

a, autoselect, catalog, r, row = f.a, f.autoselect, f.catalog, f.r, f.row
ALL = ["claude", "codex", "opencode"]


def store(cache):
    catalog.atomic_write(catalog.state_dir() / "catalog.json", json.dumps(cache).encode())
    return cache


class CatalogSubscriptions(f.Base):
    def test_discovery_uses_catalog_efforts_and_excludes_unlisted_models(self):
        published = {"good": {"reasoning_options": [{"type": "toggle", "values": ["medium"]},
                                                     {"type": "effort", "values": ["high", "low", "made-up"]}]},
                     "plain": {}, "old": {"status": "deprecated"}, "preview": {"status": "alpha"}, "new-contributor": {}}
        output = "\n".join(f"opencode-go/{model}" for model in (*published, "unknown")) + "\nopenai/elsewhere\n"
        with patch.object(r, "fetch_json", return_value={"opencode-go": {"models": published}}) as fetch, \
             patch.object(catalog.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, output)) as cli:
            expected = ({"good": ["low", "high"], "plain": []}, [])
            self.assertEqual(catalog.discover("opencode"), expected)
            self.assertEqual(cli.call_args.args[0], ["opencode", "models"])
            self.assertEqual(cli.call_args.kwargs["input"], "")
            self.assertEqual(cli.call_args.kwargs["timeout"], 15)
            fetch.assert_called_once_with(r.CATALOG_URL)
            with patch("shutil.which", return_value=None):
                self.assertEqual(catalog.discover("opencode"), expected)
            self.assertEqual(cli.call_args.args[0], [str(catalog.Path.home() / ".opencode/bin/opencode"), "models"])

    def test_unqualified_aa_rows_are_skipped_and_coding_scores_cover_opencode(self):
        data = dict(data=[aa("writer (High)", 60, .4), aa("writer (Low)", 55, .4), aa("writer", 99, .1),
                          aa("plain", 40, .1)], intelligence_index_version=5)
        runs = [dict(id="run", model="Writer", lab="Other", harness="Any", effort="high", date="2026-01-01", cost=1, score=70)]
        accounts = {"opencode": {"models": {"writer": ["high"], "plain": []}}}
        with patch.object(r, "load_aa", return_value=data), patch.object(r, "fetch_text", return_value=""), \
             patch.object(r, "parse_coding_runs", return_value=runs):
            full = catalog.benchmark("mock", accounts, ["opencode"], {"codex": []})
            restricted = catalog.benchmark("mock", accounts, ["opencode"], {"opencode": ["plain"]})
        self.assertEqual([(i["option"]["model"], i["option"]["effort"]) for i in full["rows"]], [("writer", "high"), ("plain", None)])
        self.assertEqual(full["coding"]["scores"], {"opencode/writer": 70})
        self.assertEqual([i["option"]["model"] for i in restricted["rows"]], ["plain"])

    def test_profile_changes_expire_benchmarks_and_failed_discovery_does_not_loop(self):
        files = {"claude": {"claude-opus-9": ["low"]}, "codex": {"writer": ["high"]}, "opencode": {"go": ["high"]}}
        data = dict(data=[aa(f"{model} ({efforts[0]})", 60, 1) for models in files.values() for model, efforts in models.items()],
                    intelligence_index_version=5)
        with patch.object(r, "api_key", return_value=("mock", False)), patch.object(r, "load_aa", return_value=data), \
             patch.object(r, "fetch_text", side_effect=r.RecommendationError("offline")), \
             patch.object(catalog, "discover", side_effect=lambda provider: (files[provider], [])) as discover:
            r.save_profile(r.profile_path(), ALL)
            first = catalog.refresh()
            self.assertEqual({row["option"]["provider"] for row in catalog.eligible(first)}, set(ALL))
            r.save_profile(r.profile_path(), ["codex", "claude"])
            self.assertTrue(catalog.outdated(first))
            smaller = catalog.refresh(force=False)
            self.assertEqual(smaller["benchmark"]["providers"], ["claude", "codex"])
            r.save_profile(r.profile_path(), ["opencode", "codex", "claude"])
            self.assertTrue(catalog.outdated(smaller))
            def unavailable(provider):
                if provider == "opencode":
                    raise r.RecommendationError("offline")
                return files[provider], []
            discover.side_effect = unavailable
            failed = catalog.refresh(force=False)
            self.assertEqual(failed["status"], dict(aa="ok", codex="ok", claude="ok", opencode="unavailable"))
            self.assertEqual(failed["accounts"]["opencode"], first["accounts"]["opencode"])
            self.assertEqual(failed["benchmark"]["providers"], ALL)
            self.assertEqual({row["option"]["provider"] for row in catalog.eligible(failed)}, {"codex", "claude"})
            self.assertFalse(catalog.due(failed))
            discover.reset_mock()
            self.assertEqual(catalog.refresh(force=False), failed)
            discover.assert_not_called()


class AlternateTests(f.Base):
    def setUp(self):
        super().setUp()
        r.save_profile(r.profile_path(), ALL)

    def cache(self, *extra):
        cache = super().cache(*extra)
        cache["benchmark"]["providers"] = ALL
        cache["status"]["opencode"] = "ok"
        floors = {"routine-simple": 38, "second-opinion-complex": 59, "analysis": 48, "finance": 58, "finance-complex": 65}
        cache["benchmark"]["thresholds"].update({kind: dict(min_intelligence=score) for kind, score in floors.items()})
        for item in cache["benchmark"]["rows"]:
            choice = item["option"]
            if choice["provider"] == "claude" and choice["model"] == "claude-opus-9":
                item.update(finance=67)
            if choice["provider"] == "codex" and choice["model"] == "big":
                item.update(finance=60)
            if choice["provider"] == "codex" and choice["model"] == "mid":
                item.update(finance=55)
        return store(cache)

    def test_alternates_use_near_coding_and_price_cap(self):
        cache = self.cache(row("opencode", "talker", "low", 70, .10), row("opencode", "cheap", "low", 53, .30),
                           row("opencode", "near", "low", 55, .32), row("opencode", "pricy", "low", 75, 2.51),
                           row("opencode", "heavy", "max", 80, .01))
        cache["benchmark"]["coding"] = dict(scores={"opencode/talker": 20, "opencode/cheap": 80, "opencode/near": 70,
                                                    "opencode/pricy": 90, "opencode/heavy": 90}, floors={"routine": 60})
        result = autoselect.first_run(cache)
        self.assertEqual(result["alternates"]["routine"][1],
                         dict(provider="opencode", model="near", effort="low", cost_per_task_usd=.32, score=55,
                              floor=48, index="general", coding=70, below=False))
        self.cache(row("opencode", "over-budget", "low", 70, 2.51))
        self.assertEqual([i["provider"] for i in autoselect.update()["alternates"]["routine"]], ["claude"])
        self.assertNotIn("escalation", result["alternates"])

    def test_below_floor_chooses_cheapest_near_top_score_with_coding_gate(self):
        cache = self.cache(row("opencode", "best-talker", "low", 50, .1), row("opencode", "best-proven", "low", 49, .4),
                           row("opencode", "near-proven", "low", 47, .3), row("opencode", "too-weak", "low", 46, .2))
        cache["benchmark"]["coding"] = dict(scores={"opencode/best-talker": 10, "opencode/best-proven": 70,
                                                    "opencode/near-proven": 75, "opencode/too-weak": 73}, floors={"complex": 60})
        go = autoselect.first_run(cache)["alternates"]["complex"][1]
        self.assertEqual((go["model"], go["score"], go["floor"], go["coding"], go["below"]), ("near-proven", 47, 51, 75, True))
        self.assertNotIn("opencode", [row["provider"] for row in autoselect.chain("complex")])

    def test_chain_orders_by_value_keeps_reviewer_first_and_respects_blocks(self):
        cache = self.cache(row("opencode", "fast", "low", 53, .46), row("opencode", "reviewer", "low", 56, .8),
                           row("codex", "starter", "low", 47, .2))
        cache["benchmark"]["thresholds"]["routine-simple"]["min_intelligence"] = 47
        autoselect.first_run(cache)
        self.assertEqual([i["provider"] for i in autoselect.chain("routine")], ["opencode", "codex", "claude"])
        self.assertEqual([i["provider"] for i in autoselect.chain("second-opinion")], ["codex", "opencode", "claude"])
        self.assertEqual([i["provider"] for i in autoselect.chain("routine", blocked=["codex"])], ["opencode", "claude"])
        with patch.dict(os.environ, ARCH_ADVISOR_DIFFICULTY="simple"):
            self.assertEqual([(i["provider"], i.get("below", False)) for i in autoselect.chain("routine")],
                             [("codex", False), ("opencode", False), ("claude", True)])
        with patch.dict(os.environ, ARCH_ADVISOR_DIFFICULTY="complex"):
            self.assertEqual([i["provider"] for i in autoselect.chain("second-opinion")], ["claude"])
        r.save_profile(r.profile_path(), ["claude", "codex"])
        self.assertEqual([i["provider"] for i in autoselect.chain("routine")], ["codex", "claude"])
        self.assertEqual(autoselect.option("routine")["provider"], "codex")
        self.assertEqual(autoselect.resolve("routine", "auto", "auto"), ("mid", "medium"))

    def test_cheaper_claude_never_replaces_the_lane_client_but_is_next(self):
        autoselect.first_run(self.cache(row("claude", "claude-opus-10", "low", 56, .10),
                                        row("opencode", "fast", "low", 48, .51)))
        self.assertEqual([i["provider"] for i in autoselect.chain("routine")], ["codex", "claude", "opencode"])
        self.assertEqual([i["provider"] for i in autoselect.chain("second-opinion")], ["codex", "claude"])

    def test_table_shows_what_runs_without_codex(self):
        autoselect.first_run(self.cache(row("opencode", "go", "low", 53, 2)))
        self.assertIn("In Codex", autoselect.table())
        r.save_profile(r.profile_path(), ["claude", "opencode"])
        text = autoselect.table()
        self.assertNotIn("In Codex", text)
        self.assertNotIn("mid/medium", text)
        self.assertRegex(text, r"Code\s+\S+\s+\S+\s+claude-opus")

    def test_missing_primary_can_still_have_a_below_floor_chain_choice(self):
        r.save_profile(r.profile_path(), ["codex"])
        cache = self.cache()
        cache["benchmark"]["providers"] = ["codex"]
        cache["benchmark"]["thresholds"]["routine"]["min_intelligence"] = 60
        autoselect.first_run(cache)
        self.assertIsNone(autoselect.option("routine"))
        self.assertEqual([(i["provider"], i["model"], i["below"]) for i in autoselect.chain("routine")], [("codex", "big", True)])

    def test_refill_preserves_older_readers_choices(self):
        cache = self.cache(row("opencode", "go", "low", 54, .4))
        autoselect.first_run(cache)
        path = autoselect.path()
        old = json.loads(path.read_text())
        old.pop("alternates")
        old["roles"]["routine"].update(model="big", effort="medium")
        path.write_text(json.dumps(old))
        autoselect.first_run(cache)
        new = json.loads(path.read_text())
        restored = new.pop("alternates")
        self.assertEqual(new, old)
        self.assertEqual({i["provider"] for i in restored["routine"]}, {"claude", "opencode"})
        for part in ("roles", "tasks", "levels"):
            self.assertTrue(all(i["provider"] == autoselect.POLICY[role][0] for role, i in new[part].items()))

    def test_new_chain_leader_is_suggested_and_alternate_only_update_is_undoable(self):
        first = autoselect.first_run(self.cache(row("opencode", "old-go", "low", 54, .8)))
        both = self.cache(row("opencode", "new-go", "low", 55, .3), row("codex", "next", "low", 52, .35))
        self.assertEqual({i["to"]["model"] for i in autoselect.changes(both) if i["role"] == "routine"}, {"new-go", "next"})
        new = self.cache(row("opencode", "old-go", "low", 54, .8), row("opencode", "new-go", "low", 55, .3))
        autoselect.first_run(new)
        self.assertEqual(autoselect.load(), first)
        self.assertIn("routine mid/medium → OpenCode Go new-go/low", autoselect.notice(new)[1])
        self.assertIn("opencode/new-go", autoselect.known(new))
        self.assertEqual(autoselect.chain("routine")[0]["provider"], "codex")
        updated = autoselect.update()
        self.assertEqual(updated["roles"], first["roles"])
        self.assertEqual(autoselect.chain("routine")[0]["model"], "new-go")
        autoselect.update()
        self.assertEqual(autoselect.undo()["alternates"], first["alternates"])
        self.assertEqual(autoselect.changes(new), [])

    def test_advise_and_table_include_opencode_subjects_and_weak_choices(self):
        autoselect.first_run(self.cache(row("opencode", "go", "low", 53, .3, finance=60)))
        self.assertIn("OpenCode with go at effort low costs less than half", autoselect.advise("finance", "standard", "claude"))
        blocked = ("claude", "codex")
        self.assertIn("OpenCode with go at effort low is enough", autoselect.advise("finance", "standard", "claude", blocked))
        self.assertIn("OpenCode with go at effort low (below the usual quality floor)",
                      autoselect.advise("finance", "complex", "claude", blocked))
        self.assertNotIn("OpenCode", autoselect.advise("finance", "standard", "claude", ("opencode",)))
        text = autoselect.table()
        self.assertIn("In OpenCode Go", text)
        go = text.split("In OpenCode Go")[1]
        self.assertRegex(go, r"Code: security, failed twice\s+—\s+—\s+—")
        self.assertRegex(go, r"Final review\s+—\s+—\s+—")
        self.assertRegex(go, r"Finance\s+—\s+go/low \$0\.30\s+go/low \$0\.30 \(weak\)\s+finance index")
        self.assertEqual(text.count("Weak means below the usual quality floor."), 1)
        r.save_profile(r.profile_path(), ["claude", "codex"])
        self.assertNotIn("In OpenCode Go", autoselect.table())


class SubscriptionCommand(f.Base):
    def setUp(self):
        super().setUp()
        files = {"claude": {"claude-opus-9": ["low"]}, "codex": {"writer": ["high"]}, "opencode": {"go": ["high"]}}
        data = dict(data=[aa(f"{model} ({efforts[0]})", 60, 1) for models in files.values() for model, efforts in models.items()],
                    intelligence_index_version=5)
        for mock in (patch.object(r, "api_key", return_value=("mock", False)), patch.object(r, "load_aa", return_value=data),
                     patch.object(r, "fetch_text", side_effect=r.RecommendationError("offline")),
                     patch.object(catalog, "discover", side_effect=lambda provider: (files[provider], []))):
            mock.start()
            self.addCleanup(mock.stop)

    def models(self, *providers):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            result = a.main(["--cd", str(self.repo), "models", "--subscriptions", *providers])
        return result, output.getvalue()

    def test_saves_profile_updates_and_prints_table_without_redundant_refresh(self):
        status, text = self.models(*ALL)
        self.assertEqual(status, 0)
        self.assertEqual(r.read_json(r.profile_path()), {"providers": ALL})
        self.assertIn("In OpenCode Go", text)
        self.assertEqual(autoselect.load()["alternates"]["routine"][1]["provider"], "opencode")
        with patch.object(catalog, "refresh", side_effect=AssertionError):
            self.assertEqual(self.models(*ALL)[0], 0)
        self.assertEqual(self.models("codex", "claude")[0], 0)
        self.assertEqual(catalog.profile(), ["codex", "claude"])

    def test_aa_failure_leaves_choice_and_applies_saved_profile_at_next_daily_check(self):
        self.assertEqual(self.models("claude", "codex")[0], 0)
        before = autoselect.path().read_bytes()
        with patch.object(r, "load_aa", side_effect=r.RecommendationError("offline")):
            status, text = self.models(*ALL)
        self.assertEqual(status, 0)
        self.assertIn("updated at the next daily check", text)
        self.assertEqual(catalog.profile(), ALL)
        self.assertEqual(autoselect.path().read_bytes(), before)
        with patch.object(time, "time", return_value=catalog.read()["attempt"] + catalog.DAY):
            catalog.refresh(force=False)
        self.assertEqual(autoselect.load()["alternates"]["routine"][1]["provider"], "opencode")
        self.assertFalse(autoselect.pending_path().exists())

    def test_key_added_after_the_daily_check_is_used_at_once(self):
        r.save_profile(r.profile_path(), ALL)
        available = {"claude": ["claude-opus-9"], "codex": ["writer"], "opencode": ["go"]}
        with patch.object(r, "api_key", side_effect=r.RecommendationError("no key")):
            catalog.refresh(available=available)
            self.assertIn("Add an Artificial Analysis key", self.models(*ALL)[1])
        status, text = self.models(*ALL)
        self.assertEqual(status, 0)
        self.assertIn("In OpenCode Go", text)
        self.assertEqual(catalog.read()["available"], available)

    def test_single_subscription_and_invalid_provider(self):
        status, text = self.models("opencode")
        self.assertEqual(status, 0)
        self.assertIn("In OpenCode Go", text)
        self.assertEqual(catalog.profile(), ["opencode"])
        self.assertEqual(autoselect.load()["roles"], {})
        self.assertEqual(autoselect.chain("routine")[0]["provider"], "opencode")
        self.assertIsNone(autoselect.option("routine"))
        with contextlib.redirect_stderr(io.StringIO()) as error, self.assertRaises(SystemExit) as invalid:
            self.models("unknown")
        self.assertEqual(invalid.exception.code, 2)
        self.assertIn("invalid choice", error.getvalue())
        self.assertEqual(catalog.profile(), ["opencode"])
        self.assertEqual(self.models("codex")[0], 0)
        self.assertEqual(catalog.profile(), ["codex"])
