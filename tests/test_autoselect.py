"""First-run model choice, update suggestions, task routing and thread resume. No model calls or network."""
import json
import os
from pathlib import Path
import re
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
import autoselect
import catalog
import observe
import recommend as r
import routing
import threads

THREAD = "01a2a478-6a6f-7770-9f9d-e6d4105eeadf"


def row(provider, model, effort, score, cost, documents=None, **indexes):
    return dict(option=dict(provider=provider, model=model, effort=effort), intelligence=score, documents=documents, cost_per_task_usd=cost, **indexes)


class Base(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name).resolve()
        self.repo = self.work / "repo"
        (self.repo / ".git").mkdir(parents=True)
        (self.repo / ".git/HEAD").touch()
        env = patch.dict(os.environ, ARCH_ADVISOR_STATE_DIR=str(self.work / "state"), CODEX_HOME=str(self.work / "codex"),
                         CLAUDE_CONFIG_DIR=str(self.work / "claude"), XDG_CONFIG_HOME=str(self.work / "profile"),
                         ARCH_ADVISOR_TELEMETRY="1", ARCH_ADVISOR_REFRESH="0", ARCH_ADVISOR_NESTED="0",
                         ARCH_ADVISOR_CONFIG="", ARCH_ADVISOR_CODEX_CONFIG="", ARCH_ADVISOR_ROUTING="1")
        env.start()
        self.addCleanup(env.stop)
        which = patch("shutil.which", side_effect=lambda name: name)
        which.start()
        self.addCleanup(which.stop)

    def cache(self, *extra):
        rows = [row("codex", "small", "high", 20, .1), row("codex", "mid", "medium", 48, .5), row("codex", "mid", "high", 51, .7),
                row("codex", "mid", "max", 60, .9), row("codex", "big", "medium", 54, 1.2),
                row("claude", "claude-opus-9", "low", 59, 1.4, 66), row("claude", "claude-opus-9", "max", 70, 1.0, 80),
                row("claude", "claude-sonnet-9", "low", 46, .6, 60), *extra]
        accounts = {}
        for item in rows:
            choice = item["option"]
            accounts.setdefault(choice["provider"], dict(models={}))["models"].setdefault(choice["model"], []).append(choice["effort"])
        floors = dict(routine=48, complex=51, documents=59, escalation=58, session=58, verification=51, **{"second-opinion": 54})
        value = dict(attempt=time.time(), accounts=accounts, available=None, status=dict(aa="ok", codex="ok", claude="ok"),
                     benchmark=dict(schema=catalog.SCHEMA, levels=catalog.LEVELS, rows=rows, updated=time.time(), version=5, source="AA",
                                    thresholds={role: dict(min_percentile=catalog.FLOORS.get(role, 75), min_intelligence=floor) for role, floor in floors.items()}))
        catalog.atomic_write(catalog.state_dir() / "catalog.json", json.dumps(value).encode())
        return value

    def rollout(self, totals=(100, 10, 80, 0), effort="medium"):
        folder = self.work / "codex/sessions/2026/12/23"
        folder.mkdir(parents=True, exist_ok=True)
        lines = [dict(type="turn_context", payload=dict(model="thread-model", effort=effort, cwd=str(self.repo)))]
        if totals:
            lines.append(dict(type="token_usage_record", payload=dict(thread_token_usage=dict(zip(threads.FIELDS, totals)))))
        (folder / f"rollout-2026-12-23T00-00-00-{THREAD}.jsonl").write_text("not json\n" + "\n".join(map(json.dumps, lines)) + "\n")

    def chosen(self, roles=autoselect.SHARED):
        return {role: autoselect.label(item) for role, item in autoselect.load()["roles"].items() if role in roles}


class SelectionTests(Base):
    def test_no_model_id_is_fixed_in_shipped_code_or_settings(self):
        files = [*ROOT.glob("codex/scripts/*.py"), *ROOT.glob("scripts/*"), ROOT / "config/lanes.json",
                 ROOT / "codex/config/defaults.json", ROOT / ".claude-plugin/plugin.json", *ROOT.glob("agents/*.md")]
        for path in filter(Path.is_file, files):
            self.assertIsNone(re.search(r"gpt-\d|claude-(?:opus|sonnet|haiku|fable)-\d", path.read_text(), re.I), path)

    def test_first_run_picks_cheapest_above_floor_and_never_a_maximum_effort(self):
        autoselect.first_run(self.cache())
        self.assertEqual(self.chosen(), {
            "routine": "mid/medium", "complex": "mid/high", "second-opinion": "big/medium", "second-opinion-claude": "claude-opus-9/low",
            "escalation": "claude-opus-9/low", "documents": "claude-sonnet-9/low"})

    def test_reviewer_differs_from_implementers_when_possible(self):
        autoselect.first_run(self.cache(row("codex", "mid", "xhigh", 55, .8)))
        self.assertEqual(self.chosen()["second-opinion"], "big/medium")

    def test_a_new_model_that_wins_is_used_at_once_and_can_be_undone(self):
        before = autoselect.first_run(self.cache())
        # A known model that becomes the winner is not a reason to interrupt.
        autoselect.first_run(self.cache(row("codex", "small", "xhigh", 49, .2)))
        self.assertEqual(autoselect.load(), before)
        self.assertEqual(autoselect.changes(catalog.read()), [])
        cache = self.cache(row("codex", "next", "low", 52, .3))
        self.assertIn("routine", {item["role"] for item in autoselect.changes(cache)})
        updated = autoselect.first_run(cache)
        key, text = autoselect.notice(cache)
        self.assertIn("models updated · routine mid/medium → next/low (AA 52, $0.30/task)", text)
        self.assertIn("models --undo", text)
        self.assertEqual(self.chosen()["routine"], "next/low")
        # The same data changes nothing more and keeps the undo point.
        self.assertEqual(autoselect.first_run(cache), updated)
        with patch("builtins.print") as output:
            self.assertEqual(a.main(["--cd", str(self.repo), "models", "--undo"]), 0)
        self.assertEqual(json.loads(output.call_args.args[0])["suggested"], [])
        self.assertEqual(self.chosen(autoselect.POLICY), {role: autoselect.label(item) for role, item in before["roles"].items()})
        # The model that was undone does not come back with the next check.
        autoselect.first_run(cache)
        self.assertEqual(self.chosen()["routine"], "mid/medium")
        self.assertIsNone(autoselect.notice(cache))
        with self.assertRaises(ValueError):
            autoselect.undo()

    def test_update_never_touches_a_saved_model(self):
        autoselect.first_run(self.cache())
        path = self.work / "claude/settings.json"
        path.parent.mkdir()
        path.write_text(json.dumps(dict(pluginConfigs={"arch-advisor@arch-advisor": dict(options=dict(routine_model="pinned"))})))
        autoselect.first_run(self.cache(row("codex", "next", "low", 52, .3)))
        self.assertEqual(self.chosen()["routine"], "next/low")
        self.assertEqual(a.current(self.repo, "claude", "routine")["model"], "pinned")

    def test_removed_model_is_replaced(self):
        autoselect.first_run(self.cache())
        cache = self.cache(row("codex", "small", "xhigh", 49, .9))
        cache["benchmark"]["rows"] = [item for item in cache["benchmark"]["rows"] if item["option"]["model"] != "mid"]
        del cache["accounts"]["codex"]["models"]["mid"]
        self.assertEqual(autoselect.changes(cache)[0]["to"]["model"], "small")
        autoselect.first_run(cache)
        self.assertEqual(self.chosen()["routine"], "small/xhigh")

    def test_notice_is_shown_once_per_choice(self):
        autoselect.first_run(self.cache())
        event = dict(session_id="s", cwd=str(self.repo), hook_event_name="UserPromptSubmit", prompt="olá", turn_id="1")
        for telemetry in ("1", "0"):
            with patch.dict(os.environ, ARCH_ADVISOR_REFRESH="1", ARCH_ADVISOR_TELEMETRY=telemetry), \
                 patch.object(catalog, "schedule") as schedule:
                self.assertIn("models chosen from your account", observe.handle("codex", event))
                self.assertNotIn("models chosen", observe.handle("codex", dict(event, turn_id="2")) or "")
                self.assertEqual(schedule.call_count, 2)
            (self.work / "state/selection-notices.json").unlink()

    def test_collection_off_still_updates_models_without_a_database(self):
        autoselect.first_run(self.cache())
        event = dict(session_id="s", cwd=str(self.repo), hook_event_name="UserPromptSubmit", prompt="olá", turn_id="1")
        with patch.dict(os.environ, ARCH_ADVISOR_REFRESH="1", ARCH_ADVISOR_TELEMETRY="0"), patch.object(catalog, "schedule"):
            observe.handle("claude", event)
            self.cache(row("codex", "next", "low", 52, .3))
            self.assertIn("mid/medium → next/low", observe.handle("claude", event))
            self.assertIsNone(observe.handle("claude", event))
        self.assertEqual(list((self.work / "state").glob("*.sqlite3")), [])

    def test_first_lane_call_chooses_when_the_background_check_has_not(self):
        with patch.dict(os.environ, ARCH_ADVISOR_REFRESH="1"), patch.object(r, "api_key", return_value=("k", False)), \
             patch.object(catalog, "refresh", side_effect=lambda **_: autoselect.first_run(self.cache()) and {}) as refresh:
            autoselect.ensure()
            autoselect.ensure()
        self.assertEqual(refresh.call_count, 1)
        self.assertEqual(self.chosen()["routine"], "mid/medium")

    def test_without_a_key_there_is_no_refresh_and_no_choice(self):
        with patch.dict(os.environ, ARCH_ADVISOR_REFRESH="1"), patch.object(r, "api_key", side_effect=r.RecommendationError("no key")), \
             patch.object(catalog, "refresh", side_effect=AssertionError):
            autoselect.ensure()
        self.assertEqual(autoselect.resolve("routine", "auto", "auto"), (None, None))
        self.assertNotIn("--model", advisor.command("codex", None, None, self.repo, "read-only", "final"))

    def test_damaged_choice_is_ignored(self):
        autoselect.first_run(self.cache())
        for text in ("{", "[]", json.dumps(dict(version=1, known=[], roles={"routine": dict(provider="claude", model="x", effort=None)}))):
            autoselect.path().write_text(text)
            self.assertEqual(autoselect.load(), {})

    def test_automatic_lane_reaches_both_runners_and_saved_settings_win(self):
        autoselect.first_run(self.cache())
        for host in ("claude", "codex"):
            self.assertEqual(a.current(self.repo, host, "routine"), dict(provider="codex", model="mid", effort="medium"))
        self.assertEqual(a.evaluations(self.repo, "claude", "general")["roles"][1]["reason"], "automatic_selection")
        path = self.work / "claude/settings.json"
        path.parent.mkdir()
        for options, expected in (({"routine_model": "pinned"}, ("pinned", None)), ({"routine_effort": "low"}, ("mid", "low")),
                                  ({"routine_effort": "inherit"}, ("mid", None)), ({"routine_model": "pinned", "routine_effort": "high"}, ("pinned", "high"))):
            path.write_text(json.dumps(dict(pluginConfigs={"arch-advisor@arch-advisor": dict(options=options)})))
            choice = a.current(self.repo, "claude", "routine")
            self.assertEqual((choice["model"], choice["effort"]), expected)


class ReviewRegressionTests(Base):
    """One test per defect found in the review of the first version."""
    def store(self, cache):
        catalog.atomic_write(catalog.state_dir() / "catalog.json", json.dumps(cache).encode())
        return cache

    def models(self, *arguments):
        with patch("builtins.print") as output:
            code = a.main(["--cd", str(self.repo), "models", *arguments])
        return code, output.call_args.args[0]

    def test_floors_from_an_older_version_are_refreshed_before_choosing(self):
        cache = self.cache()
        cache["benchmark"]["thresholds"]["routine"]["min_percentile"] = 50
        del cache["benchmark"]["thresholds"]["escalation"]
        self.store(cache)
        self.assertEqual(autoselect.first_run(cache), {})
        with patch.dict(os.environ, ARCH_ADVISOR_REFRESH="1"), patch.object(catalog.subprocess, "Popen") as launch:
            catalog.schedule()
            launch.assert_called_once()
            with patch.object(r, "api_key", return_value=("k", False)), patch.object(
                    catalog, "refresh", side_effect=lambda **_: autoselect.first_run(self.cache()) and {}) as refresh:
                autoselect.ensure()
            refresh.assert_called_once()
        self.assertIn("escalation", self.chosen())

    def test_hook_makes_a_missing_choice_from_current_data_and_never_offers_to_pin_an_automatic_lane(self):
        self.cache()
        for host in ("claude", "codex"):
            role = a.evaluations(self.repo, host, "general")["roles"][1]
            self.assertEqual((role["action"], role["reason"]), ("keep", "automatic_selection_pending"))
        event = dict(session_id="s", cwd=str(self.repo), hook_event_name="UserPromptSubmit", prompt="olá", turn_id="1")
        with patch.dict(os.environ, ARCH_ADVISOR_REFRESH="1"), patch.object(catalog, "schedule"):
            self.assertIn("models chosen", observe.handle("claude", event))
        self.assertEqual(self.chosen()["routine"], "mid/medium")

    def test_model_allowlist_survives_the_first_choice_and_updates(self):
        allowed = {"codex": ["mid"], "claude": []}
        cache = self.store(dict(self.cache(), available=allowed, attempt=0))
        with patch.dict(os.environ, ARCH_ADVISOR_REFRESH="1"), patch.object(r, "api_key", return_value=("k", False)), \
             patch.object(catalog, "discover", side_effect=OSError), patch.object(r, "load_aa", side_effect=OSError):
            autoselect.ensure()
            self.assertEqual(catalog.read()["available"], allowed)
            self.store(cache)
            self.assertEqual(self.models("--update")[0], 4)
        self.assertEqual(catalog.read()["available"], allowed)

    def test_update_keeps_roles_of_a_client_that_did_not_answer(self):
        autoselect.first_run(self.cache())
        before = self.chosen()
        cache = self.cache(row("codex", "next", "low", 52, .3))
        cache["status"]["claude"] = "unavailable"
        self.store(cache)
        autoselect.update()
        self.assertEqual(self.chosen(), dict(before, routine="next/low", complex="big/medium"))
        self.assertEqual(autoselect.changes(self.cache(row("codex", "next", "low", 52, .3))), [])

    def test_second_update_keeps_the_undo_point(self):
        autoselect.first_run(self.cache())
        self.cache(row("codex", "next", "low", 52, .3))
        autoselect.update()
        autoselect.update()
        autoselect.undo()
        self.assertEqual(self.chosen()["routine"], "mid/medium")

    def test_retired_model_without_replacement_and_retired_effort_are_reported(self):
        autoselect.first_run(self.cache())
        cache = self.cache()
        del cache["accounts"]["claude"]["models"]["claude-opus-9"]
        lost = {item["role"]: item["to"] for item in autoselect.changes(cache)}
        self.assertLessEqual({"escalation", "second-opinion-claude", "planning"}, lost.keys())
        self.assertEqual(set(lost.values()), {None})
        self.store(cache)
        autoselect.first_run(cache)
        self.assertRegex(autoselect.notice(cache)[1], r"second-opinion-claude, escalation, .*claude-opus-9/low → no longer available")
        self.assertNotIn("escalation", self.chosen())
        self.assertEqual(self.chosen()["documents"], "claude-sonnet-9/low")
        cache = self.cache(row("codex", "small", "xhigh", 49, .9))
        cache["accounts"]["codex"]["models"]["mid"].remove("medium")
        self.assertEqual([(i["role"], autoselect.label(i["to"])) for i in autoselect.changes(cache) if i["role"] == "routine"],
                         [("routine", "mid/high")])

    def test_missing_benchmark_is_explained(self):
        cache = self.cache()
        autoselect.first_run(cache)
        del cache["benchmark"]
        cache["status"]["aa"] = "key_unavailable"
        self.store(cache)
        self.assertEqual(autoselect.changes(cache), [])
        self.assertEqual(self.models()[0], 0)
        with patch.object(catalog, "refresh", return_value=cache):
            code, message = self.models("--update")
        self.assertEqual(code, 4)
        self.assertIn("No current benchmark data", message)

    def test_unwritable_state_falls_back_at_once(self):
        for text in ("unable to open database file", "attempt to write a readonly database"):
            with patch.dict(os.environ, ARCH_ADVISOR_REFRESH="1"), patch.object(r, "api_key", return_value=("k", False)), \
                 patch.object(catalog.sqlite3, "connect") as connect, patch.object(autoselect.time, "sleep", side_effect=AssertionError):
                connect.return_value.execute.side_effect = sqlite3.OperationalError(text)
                autoselect.ensure()
        self.assertEqual(autoselect.load(), {})

    def test_reference_points_leave_out_maximum_effort(self):
        rows = [dict(id=name, name=name, intelligence=score, cost_per_task_usd=cost)
                for name, score, cost in (("m (Max)", 60, 1), ("m (High)", 55, 2))]
        self.assertEqual({item["id"] for item in r.choices(rows).values()}, {"m (High)"})
        self.assertEqual(set(r.choices(rows[:1]).values()), {None})

    def test_escalation_uses_the_version_its_alias_runs(self):
        older = row("claude", "claude-opus-8-5", "low", 58, .2)
        autoselect.first_run(self.cache(older))
        self.assertEqual(self.chosen()["escalation"], "claude-opus-9/low")
        self.assertEqual(self.chosen()["second-opinion-claude"], "claude-opus-8-5/low")
        names = ["claude-opus-5-6", "claude-opus-5-10", "claude-haiku-4-5-20251001", "claude-haiku-5"]
        self.assertEqual([name for name in names if autoselect.newest(name, names)], ["claude-opus-5-10", "claude-haiku-5"])

    def test_first_choice_runs_only_for_a_lane_that_needs_it(self):
        command = ["advisor.py", "run", "routine", "--cd", str(self.repo)]
        path = advisor.user_path()
        with patch.object(autoselect, "ensure") as ensure, patch.object(advisor, "invocation", return_value=0):
            for extra, expected in ((["--dry-run"], 0), (["--resume", THREAD], 0), ([], 1)):
                with patch.object(sys, "argv", command + extra):
                    advisor.main()
                self.assertEqual(ensure.call_count, expected, extra)
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(dict(lanes=dict(routine=dict(model="pinned", effort=None)))))
            with patch.object(sys, "argv", command):
                advisor.main()
            self.assertEqual(ensure.call_count, 1)

    def test_sources_parse_on_the_oldest_supported_python(self):
        # Nested quotes in f-strings need 3.12; ast.parse cannot flag them on newer versions.
        nested = re.compile(r"""f"[^"\n]*\{[^}"\n]*"[^}\n]*\}""")
        for path in [*ROOT.glob("codex/scripts/*.py"), *ROOT.glob("scripts/*.py")]:
            for number, line in enumerate(path.read_text().splitlines(), 1):
                self.assertIsNone(nested.search(line), f"{path.name}:{number}")


class KindTests(Base):
    """Each kind of work is judged on its own benchmark."""
    def kinds(self, *extra, **floors):
        cache = self.cache(*extra)
        for kind, floor in dict(analysis=51, **floors).items():
            cache["benchmark"]["thresholds"][kind] = dict(min_percentile=75, min_intelligence=floor)
        catalog.atomic_write(catalog.state_dir() / "catalog.json", json.dumps(cache).encode())
        return cache

    def test_each_kind_uses_its_own_index_in_each_client(self):
        cache = self.kinds(row("claude", "claude-sonnet-9", "high", 53, 1.2, 64, finance=62, legal=55),
                           row("codex", "big", "high", 57, 2.4, 63, finance=61, legal=59), finance=60, legal=58)
        for item in cache["benchmark"]["rows"]:
            if item["option"] == dict(provider="codex", model="mid", effort="high"):
                item.update(finance=50, legal=50, documents=50)
        autoselect.first_run(cache)
        chosen = self.chosen(autoselect.POLICY)
        self.assertEqual({role: chosen.get(role) for role in ("analysis", "analysis-codex", "documents", "documents-codex", "finance",
                                                              "finance-codex", "legal", "legal-codex", "planning", "planning-codex")}, {
            "analysis": "claude-sonnet-9/high", "analysis-codex": "mid/high", "documents": "claude-sonnet-9/low",
            "documents-codex": "big/high", "finance": "claude-sonnet-9/high", "finance-codex": "big/high",
            "legal": None, "legal-codex": "big/high", "planning": "claude-opus-9/low", "planning-codex": None})

    def test_index_that_skipped_the_general_choice_falls_back_to_it(self):
        # Only an older, dearer model has a healthcare score below maximum effort.
        cache = self.kinds(row("claude", "claude-opus-8", "xhigh", 54, 7.4, 60, healthcare=54), healthcare=50)
        roles = autoselect.first_run(cache)["roles"]
        self.assertEqual(autoselect.label(roles["healthcare"]), autoselect.label(roles["analysis"]))
        self.assertEqual(roles["healthcare"]["index"], "general")
        # AA may publish no index at all for a kind.
        self.assertEqual(autoselect.label(roles["economics"]), autoselect.label(roles["analysis"]))
        self.assertFalse(catalog.due(cache))

    def test_code_roles_need_coding_evidence_when_it_exists(self):
        cache = self.kinds(row("codex", "talker", "low", 53, .2))
        autoselect.first_run(cache)
        self.assertEqual((self.chosen()["routine"], self.chosen()["complex"]), ("talker/low", "talker/low"))
        cache["benchmark"]["coding"] = dict(scores={"codex/talker": 15, "codex/mid": 61, "claude/claude-opus-9": 70},
                                            floors=dict.fromkeys(catalog.CODE_ROLES, 57))
        roles = autoselect.choose(cache)
        self.assertEqual([autoselect.label(roles[role]) for role in ("routine", "complex", "analysis-codex")],
                         ["mid/medium", "mid/high", "talker/low"])
        self.assertEqual((roles["routine"]["coding"], roles["routine"]["score"]), (61, 48))
        # Without a proven model, general quality decides, as before.
        cache["benchmark"]["coding"]["scores"] = {"codex/talker": 15}
        self.assertEqual(autoselect.label(autoselect.choose(cache)["routine"]), "talker/low")

    def test_coding_results_give_scores_and_floors_and_survive_an_outage(self):
        run = dict(lab="OpenAI", harness="Codex", effort="max", date="2026-12-01", cost=1)
        runs = [dict(run, id=str(n), model=f"Mid {n}", score=n * 10) for n in range(1, 11)]
        entries = [dict(provider="codex", model_id="mid-6", keys={"mid6"}, coding_keys={"mid6"})]
        with patch.object(r, "fetch_text", return_value=""), patch.object(r, "parse_coding_runs", return_value=runs):
            found = catalog.coding(entries, None)
        self.assertEqual(found["scores"], {"codex/mid-6": 60})
        self.assertEqual(found["floors"], {"routine": 70, "complex": 80, "second-opinion": 80, "escalation": 90,
                                           "routine-simple": 50, "second-opinion-complex": 90})
        with patch.object(r, "fetch_text", side_effect=r.RecommendationError("offline")):
            self.assertEqual(catalog.coding(entries, found), found)

    def test_older_selection_is_chosen_again_once_and_stays_readable(self):
        cache = self.kinds()
        autoselect.first_run(cache)
        path = autoselect.path()
        old = json.loads(path.read_text())
        self.assertEqual(set(old["roles"]), set(autoselect.SHARED))
        self.assertFalse(set(autoselect.EXTRA) & {role for part in ("roles", "tasks", "levels", "alternates") for role in old[part]})
        del old["rules"], old["tasks"], old["extra"]
        old["roles"]["routine"].update(model="big", effort="medium")
        path.write_text(json.dumps(old))
        stale = json.loads(json.dumps(cache))
        del stale["benchmark"]["schema"]
        self.assertTrue(catalog.due(stale))
        autoselect.first_run(stale)
        self.assertNotIn("planning", autoselect.load()["roles"])
        autoselect.first_run(cache)
        self.assertEqual(self.chosen()["routine"], "mid/medium")
        self.assertIn("routine big/medium → mid/medium", autoselect.notice(cache)[1])
        autoselect.undo()
        autoselect.first_run(cache)
        self.assertEqual(self.chosen()["routine"], "big/medium")
        self.assertEqual(self.chosen(["planning"]), {"planning": "claude-opus-9/low"})
        self.assertEqual(autoselect.changes(cache), [])

    def test_undo_restores_kinds_and_keeps_those_it_never_had(self):
        autoselect.first_run(self.kinds())
        before = self.chosen(autoselect.POLICY)
        self.kinds(row("codex", "next", "low", 52, .3))
        autoselect.update()
        self.assertEqual(self.chosen(["analysis-codex"]), {"analysis-codex": "next/low"})
        autoselect.undo()
        self.assertEqual(self.chosen(autoselect.POLICY), before)

    def test_notice_joins_kinds_that_share_a_change(self):
        autoselect.first_run(self.kinds())
        cache = self.kinds(row("codex", "next", "low", 52, .3))
        autoselect.first_run(cache)
        text = autoselect.notice(cache)[1]
        self.assertIn("analysis-codex, documents-codex, finance-codex +4 mid/high → next/low", text)
        self.assertEqual(text.count("next/low"), 2)

    def test_one_table_lists_every_kind_with_the_best_of_all_subscriptions(self):
        autoselect.first_run(self.kinds())
        with patch("builtins.print") as output:
            self.assertEqual(a.main(["--cd", str(self.repo), "models", "--table"]), 0)
        text = output.call_args.args[0]
        self.assertEqual(len(text.split("\n\n")[0].splitlines()), 5 + len(autoselect.KINDS))
        self.assertRegex(text, r"Legal +as Standard +mid/high \$0\.70\* +as Standard +legal index")
        self.assertRegex(text, r"Analysis +as Standard +mid/high \$0\.70 +as Standard +general index")
        self.assertRegex(text, r"Planning +as Standard +claude-opus-9/low \$1\.40 +as Standard +general index")


class DifficultyTests(Base):
    """The same kind of work needs a better model when it is harder."""
    def levels(self):
        cache = self.cache(row("codex", "tiny", "high", 40, .3, finance=48), row("claude", "claude-sonnet-9", "high", 54, 1.3, 64, finance=62))
        scores = {("claude-opus-9", "low"): 66, ("claude-sonnet-9", "low"): 58, ("mid", "high"): 57, ("big", "medium"): 59}
        for item in cache["benchmark"]["rows"]:
            choice = item["option"]
            item.setdefault("finance", scores.get((choice["model"], choice["effort"])))
        floors = {"analysis-simple": 40, "analysis": 51, "analysis-complex": 58, "finance-simple": 45, "finance": 58, "finance-complex": 65,
                  "routine-simple": 38, "second-opinion-complex": 59, "planning-simple": 51, "planning-complex": 59}
        cache["benchmark"]["thresholds"].update({name: dict(min_percentile=1, min_intelligence=floor) for name, floor in floors.items()})
        catalog.atomic_write(catalog.state_dir() / "catalog.json", json.dumps(cache).encode())
        return cache

    def test_each_level_has_its_own_choice(self):
        autoselect.first_run(self.levels())
        roles = {role: autoselect.label(item) for role, item in autoselect.load()["roles"].items()}
        self.assertEqual([roles.get(autoselect.name("finance", level, host)) for host in ("claude", "codex") for level in autoselect.LEVELS],
                         ["claude-sonnet-9/low", "claude-sonnet-9/low", "claude-opus-9/low", "tiny/high", "big/medium", None])
        self.assertEqual([roles[role] for role in ("routine-simple", "routine", "complex")], ["tiny/high", "mid/medium", "mid/high"])
        self.assertEqual(roles["second-opinion-claude-complex"], "claude-opus-9/low")

    def test_levels_differ_only_when_the_step_is_worth_it(self):
        def planning(*rows):
            cache = self.levels()
            cache["benchmark"]["rows"] = [row("claude", "claude-opus-9", effort, score, cost) for effort, score, cost in rows]
            cache["accounts"]["claude"]["models"]["claude-opus-9"] = ["low", "medium", "high", "xhigh"]
            cache["benchmark"]["thresholds"].update({name: dict(min_percentile=catalog.FLOORS.get(name, 1), min_intelligence=floor) for name, floor in (
                ("planning-simple", 48), ("session", 53), ("planning-complex", 58))})
            chosen = autoselect.choose(cache)
            return [chosen[autoselect.name("planning", level, "claude")]["effort"] for level in autoselect.LEVELS]
        cheap, near, better, far = ("low", 49, .74), ("medium", 54, 1.42), ("high", 59, 1.44), ("xhigh", 61, 2.2)
        # 1% more for five points is taken; the complex level is a real step up.
        self.assertEqual(planning(cheap, near, better, far), ["low", "high", "xhigh"])
        # Without a clear gain at a fair price, any gain is better than a repeated choice, up to five times the cost.
        self.assertEqual(planning(cheap, near, better, ("xhigh", 60, 2.2)), ["low", "high", "xhigh"])
        self.assertEqual(planning(cheap, near, better, ("xhigh", 62, 3.5)), ["low", "high", "xhigh"])
        self.assertEqual(planning(cheap, near, better, ("xhigh", 62, 7.5)), ["low", "high", "high"])
        self.assertEqual(planning(cheap, near, better, ("xhigh", 59, 1.8)), ["low", "high", "high"])
        # A complex floor that the standard choice misses is still reached, whatever it costs.
        self.assertEqual(planning(cheap, near, ("high", 59, 3.5)), ["low", "medium", "high"])

    def test_code_security_and_review_have_three_different_choices(self):
        cache = self.levels()
        extra = [row("claude", "claude-sonnet-9", "medium", 49, .8), row("claude", "claude-opus-9", "high", 61, 2.2), row("codex", "big", "xhigh", 60, 3)]
        cache["benchmark"]["rows"] += extra
        for item in extra:
            cache["accounts"][item["option"]["provider"]]["models"][item["option"]["model"]].append(item["option"]["effort"])
        catalog.atomic_write(catalog.state_dir() / "catalog.json", json.dumps(cache).encode())
        autoselect.first_run(cache)
        self.assertNotIn("as Standard", "\n".join(autoselect.table().splitlines()[1:5]))
        expected = {"escalation": ["claude-sonnet-9/medium", "claude-opus-9/low", "claude-opus-9/high"],
                    "second-opinion": ["claude-sonnet-9/medium", "big/medium", "big/xhigh"]}
        for level, security, review in zip(autoselect.LEVELS, *expected.values()):
            with patch.dict(os.environ, ARCH_ADVISOR_DIFFICULTY=level):
                self.assertEqual(autoselect.label(autoselect.option("escalation")), security)
                self.assertEqual(autoselect.label(autoselect.chain("second-opinion")[0]), review)
        def hint(prompt):
            return routing.hint("claude", dict(cwd=str(self.repo), prompt=prompt, hook_event_name="UserPromptSubmit"))
        text = hint("implementa o login com autenticação")
        self.assertIn("with model opus and effort low (standard; if you judge it differently: simple, model sonnet and effort medium; complex, model opus and effort high)", text)
        self.assertIn("with model opus and effort high (complex", hint("implementa a migração da autenticação"))
        self.assertIn("with model opus and effort high (complex", hint("tenta de novo"))
        # The hint names what will really run, also when another subscription leads.
        self.assertIn("second-opinion agent (claude-sonnet-9, effort medium), with `DIFFICULTY: simple`", routing.lane("claude", self.repo, "second-opinion", "simple"))

    def test_declared_difficulty_changes_automatic_lanes_only(self):
        autoselect.first_run(self.levels())
        lane = [str(ROOT / "scripts/run-lane.sh"), "routine", "--cd", str(self.repo), "--sandbox", "read-only", "--dry-run"]
        packaged = [sys.executable, "-B", str(ROOT / "codex/scripts/advisor.py"), "run", "routine", "--cd", str(self.repo), "--dry-run"]
        for command in (lane, packaged):
            for level, model in (("simple", "tiny"), ("standard", "mid"), ("complex", "mid")):
                output = subprocess.run([*command, "--difficulty", level], input="x", text=True, capture_output=True, check=True)
                self.assertRegex(output.stdout + output.stderr, rf"(?i)model\w*[=:] ?{model}\b", (command[0], level))
        # A correction stays on the thread's own model, with or without the level.
        self.rollout()
        for command in (lane, packaged):
            for extra in ([], ["--difficulty", "simple"], ["--difficulty", "complex"]):
                output = subprocess.run([*command, "--resume", THREAD, *extra], input="x", text=True, capture_output=True, check=True)
                self.assertRegex(output.stdout + output.stderr, r"(?i)model\w*[=:] ?thread-model\b", (command[0], extra))
        advisor.user_path().parent.mkdir(parents=True)
        advisor.user_path().write_text(json.dumps(dict(lanes=dict(routine=dict(model="pinned", effort="high")))))
        output = subprocess.run([*packaged, "--difficulty", "simple"], text=True, capture_output=True, check=True)
        self.assertIn("MODEL_CONFIGURED: pinned", output.stdout)

    def test_selection_without_levels_gains_them(self):
        cache = self.levels()
        autoselect.first_run(cache)
        old = json.loads(autoselect.path().read_text())
        self.assertFalse({role for role in {**old["roles"], **old["tasks"]} if role.endswith(("-simple", "-complex", "-complex-codex"))})
        del old["levels"], old["floors"]
        autoselect.path().write_text(json.dumps(old))
        before = autoselect.load()["roles"]
        autoselect.first_run(cache)
        after = autoselect.load()["roles"]
        self.assertEqual({role: after[role] for role in before}, before)
        self.assertIn("finance-complex", after)
        self.assertEqual(autoselect.changes(cache), [])
        del cache["benchmark"]["levels"]
        self.assertTrue(catalog.due(cache))

    def test_upgrade_during_an_outage_adds_the_levels_later(self):
        cache = self.levels()
        autoselect.first_run(cache)
        old = json.loads(autoselect.path().read_text())
        del old["levels"], old["floors"]
        autoselect.path().write_text(json.dumps(old))
        stale = json.loads(json.dumps(cache))
        del stale["benchmark"]["levels"]
        stale["benchmark"]["thresholds"] = {name: value for name, value in stale["benchmark"]["thresholds"].items()
                                            if not name.endswith(("-simple", "-complex"))}
        self.assertTrue(catalog.due(stale))
        catalog.atomic_write(catalog.state_dir() / "catalog.json", json.dumps(stale).encode())
        with patch.object(catalog, "discover", side_effect=OSError), patch.object(r, "api_key", return_value=("k", "test")), \
                patch.object(r, "load_aa", side_effect=r.RecommendationError("HTTP 429")) as calls:
            failed = catalog.refresh(force=False)
            catalog.refresh(force=False)
        self.assertEqual((failed["status"]["aa"], calls.call_count), ("unavailable", 1))
        autoselect.first_run(failed)
        self.assertNotIn("finance-complex", autoselect.load()["roles"])
        # Until then every level uses the standard choice.
        self.assertIn("claude-sonnet-9 at effort low is enough", autoselect.advise("finance", "complex", "claude"))
        autoselect.first_run(cache)
        self.assertIn("claude-opus-9 at effort low is enough", autoselect.advise("finance", "complex", "claude"))

    def test_prompt_difficulty_is_told_apart(self):
        for prompt, expected in (
                ("resume este contrato", "simple"), ("traduz este relatório clínico", "simple"), ("write a short memo on pricing", "simple"),
                ("um orçamento simples para a festa", "simple"), ("a quick market comparison", "simple"), ("faz um breve texto", "simple"),
                ("prepara um plano para uma pequena empresa", "standard"), ("analisa o contrato de curto prazo", "standard"),
                ("write a legal brief", "standard"), ("calcula o quick ratio", "standard"), ("prepare a short term budget", "standard"),
                ("prepare a short-term forecast", "complex"), ("prepare a small business valuation", "complex"),
                ("resumo rápido dos riscos da fusão", "complex"), ("analisa este contrato", "standard"), ("prepara o orçamento de 2027", "standard"),
                ("prepara a negociação do contrato", "complex"), ("prepara um modelo financeiro com três cenários", "complex"),
                ("resume os riscos desta aquisição", "complex"), ("faz review da arquitetura", "complex"), ("desenha a arquitectura", "complex"), ("review the auth migration", "complex")):
            self.assertEqual(routing.depth(prompt), expected, prompt)
        with patch.dict(os.environ, ARCH_ADVISOR_DIFFICULTY="complex"):
            self.assertEqual(routing.depth("resume este contrato"), "complex")

    def test_hint_uses_the_level_and_offers_the_others(self):
        autoselect.first_run(self.levels())
        def hint(prompt, host="claude"):
            return routing.hint(host, dict(cwd=str(self.repo), prompt=prompt, hook_event_name="UserPromptSubmit"))
        text = hint("prepara um modelo financeiro com três cenários")
        self.assertIn("complex finance → claude-opus-9 at effort low is enough", text)
        for host in ("claude", "codex"):
            logged = hint("prepara um modelo financeiro com três cenários", host)
            self.assertIn("this line delegates nothing", logged)
            self.assertIn("Arch Advisor log: complex finance → would delegate to", logged)
            self.assertIn("Arch Advisor log: complex finance → would stay here", logged)
        self.assertNotIn("Arch Advisor log", hint("investiga este deadlock"))
        self.assertIn("If you judge it differently: simple, Codex with tiny at effort high; standard, claude-sonnet-9 at effort low", text)
        self.assertIn("complex finance → Claude Code with claude-opus-9 at effort low is enough", hint("prepara um modelo financeiro", "codex"))
        self.assertIn("implementer-routine agent (tiny, effort high), with `DIFFICULTY: simple`", hint("corrige a gralha em todos os ficheiros"))
        self.assertIn("`advisor.py run routine` (tiny, effort high), with `--difficulty simple`", hint("corrige a gralha em todos os ficheiros", "codex"))
        self.assertIn("complex review → `advisor.py opinion`", hint("review the auth migration", "codex"))
        self.assertNotIn("ARCH_ADVISOR_DIFFICULTY", os.environ)


class RoutingTests(Base):
    def hint(self, prompt, host="claude", **fields):
        return routing.hint(host, dict(dict(cwd=str(self.repo), prompt=prompt, hook_event_name="UserPromptSubmit"), **fields))

    def test_each_task_gets_its_place_and_session_work_stays_silent(self):
        autoselect.first_run(self.cache())
        for prompt, expected in (
                ("Implementar", "implementer-routine agent (mid, effort medium)"), ("add an export button", "implementer-routine"),
                ("investiga este deadlock", "implementer-complex agent (mid, effort high)"), ("refatora o módulo", "implementer-complex"),
                ("implementa o login com autenticação", "implementer-escalation agent with model opus and effort low"),
                ("podes rever o PR?", "second-opinion agent (big, effort medium)"), ("corre os testes", "resume that lane"),
                ("create a retry strategy class", "implementer-routine"), ("ainda falha", "same lane with its CODEX_THREAD_ID"), ("tenta de novo", "failed twice"),
                ("escreve uma proposta para o cliente", "claude-sonnet-9 at effort low")):
            self.assertIn(expected, self.hint(prompt) or "", prompt)
        for prompt in ("o que faz esta função?", "faz commit e push", "corrige a gralha", "obrigado", "", "/model opus",
                       "corrige a gralha na página de autenticação", "how do I write the strategy interface?",
                       "verifica o email", "desenha a arquitectura", "<task-notification>fix it</task-notification>"):
            self.assertIsNone(self.hint(prompt), prompt)

    def test_other_work_is_told_apart_by_subject(self):
        for prompt, outside, inside in (
                ("analisa este contrato de arrendamento", "legal", "legal"), ("prepara o orçamento de 2027", "finance", "finance"),
                ("resume este relatório clínico", "healthcare", "healthcare"), ("calcula a inflação acumulada", "economics", None),
                ("escreve uma proposta de engenharia civil", "engineering", "engineering"),
                ("pesquisa ferramentas e compara preços", "analysis", None), ("write a memo on pricing", "documents", "documents"),
                ("escreve uma proposta de orçamento", "finance", "finance"), ("corrige o cálculo do IVA", None, "routine"),
                ("cria uma página para a clínica", None, "routine"), ("cria um site de finanças", None, "routine"),
                ("quanto IVA pago?", None, None), ("como faço um contrato?", None, None), ("cria um evento", None, "routine"),
                ("analisa o módulo de facturação", None, None), ("analisa o parser de faturas", None, None), ("review the tax logic", None, "review"),
                ("prepare the invoice export", None, None), ("analisa este ficheiro", "analysis", None), ("write the invoice parser", None, "routine"),
                ("obrigado", None, None), ("faz", None, None)):
            self.assertEqual((routing.kind(prompt, False), routing.kind(prompt, True)), (outside, inside), prompt)

    def test_hint_names_the_most_efficient_client_first(self):
        cache = self.cache()
        cache["benchmark"]["thresholds"]["analysis"] = dict(min_percentile=75, min_intelligence=51)
        autoselect.first_run(cache)
        prompt = "compara estas duas ferramentas"
        self.assertIn("standard analysis → Codex with mid at effort high is enough; in this client, claude-opus-9 at effort low.",
                      self.hint(prompt, cwd=str(self.work)))
        self.assertIn("mid at effort high is enough.", self.hint(prompt, "codex", cwd=str(self.work)))

    def test_only_a_real_repository_counts(self):
        nested = self.work / "outer/inner"
        nested.mkdir(parents=True)
        git = self.work / "outer/.git"
        git.mkdir()
        self.assertIsNone(self.hint("cria um evento", cwd=str(nested)))
        (git / "HEAD").touch()
        self.assertIn("implementer-routine", self.hint("cria um evento", cwd=str(nested)))
        (nested / ".git").write_text("gitdir: elsewhere")
        (git / "HEAD").unlink()
        self.assertIn("implementer-routine", self.hint("cria um evento", cwd=str(nested)))

    def test_scope_opt_out_pasted_text_and_codex_names(self):
        self.assertIsNone(self.hint("cria um evento", cwd=str(self.work)))
        self.assertIsNone(self.hint('<pasted_content id="1">\nfix the bug\n</pasted_content id="1">\nobrigado'))
        self.assertIsNone(self.hint("fix the bug", agent_id="x"))
        for prompt in ("Tenho estas subscrições: Claude Max, Codex e OpenCode Go", "I cancelled my ChatGPT subscription",
                       "tenho estas subscrições:\n- Claude Max\n- OpenCode Go",
                       "I have Claude, Codex and OpenCode Go", "tenho o Claude Max e o Codex"):
            self.assertIn("models --subscriptions", self.hint(prompt))
        for prompt in ("tenho de ler o artigo sobre subscrições do Claude", "o que é a subscrição do Codex?", "tenho o Claude aberto"):
            self.assertNotIn("models --subscriptions", self.hint(prompt) or "")
        self.assertIn("`advisor.py run routine` (client default model", self.hint("fix the bug", host="codex"))
        with patch.dict(os.environ, ARCH_ADVISOR_ROUTING="0"):
            self.assertIsNone(self.hint("fix the bug"))

    def test_installed_hooks_emit_context_without_telemetry_and_store_no_prompt(self):
        autoselect.first_run(self.cache())
        for host, base in (("claude", ROOT), ("codex", ROOT / "codex")):
            command = json.loads((base / "hooks/hooks.json").read_text())["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"]
            for telemetry in ("0", "1"):
                event = dict(session_id="s", turn_id=telemetry, cwd=str(self.repo), hook_event_name="UserPromptSubmit", prompt="corrige private-prompt")
                result = subprocess.run(command, shell=True, input=json.dumps(event), text=True, capture_output=True, check=True,
                                        env=dict(os.environ, CLAUDE_PLUGIN_ROOT=str(base), ARCH_ADVISOR_TELEMETRY=telemetry))
                output = json.loads(result.stdout)["hookSpecificOutput"]
                self.assertEqual(output["hookEventName"], "UserPromptSubmit")
                self.assertIn("(mid, effort medium)", output["additionalContext"])
                self.assertNotIn("private-prompt", result.stdout)


class ResumeTests(Base):
    def test_thread_settings_are_kept_and_mismatches_refused(self):
        self.rollout()
        self.assertEqual(threads.settings(THREAD, self.repo), ("thread-model", "medium"))
        self.assertEqual(threads.settings(THREAD, self.repo, "medium"), ("thread-model", "medium"))
        for arguments in ((THREAD, self.repo, "high"), (THREAD, self.work), (THREAD[:-1] + "0", self.repo), ("../x", self.repo)):
            with self.assertRaises(threads.ThreadError):
                threads.settings(*arguments)

    def test_resumed_usage_excludes_earlier_turns(self):
        line = json.dumps(dict(type="turn.completed", usage=dict(zip(threads.FIELDS, (250, 25, 200, 0)))))
        for totals, expected in (((100, 10, 80, 0), 165), (None, None), ((300, 10, 80, 0), None)):
            self.rollout(totals)
            usage = a.Usage(THREAD)
            usage.feed(line, "codex")
            self.assertEqual(usage.values["tokens"], expected)
        usage = a.Usage()
        usage.feed(line, "codex")
        self.assertEqual(usage.values["tokens"], 275)

    def test_both_runners_resume_with_exec_options_first(self):
        lane = [str(ROOT / "scripts/run-lane.sh"), "routine", "--cd", str(self.repo), "--sandbox", "workspace-write"]
        packaged = [sys.executable, str(ROOT / "codex/scripts/advisor.py"), "run", "routine", "--cd", str(self.repo)]
        record = self.work / "calls"
        mock = self.work / "bin/codex"
        mock.parent.mkdir()
        mock.write_text(f"""#!{sys.executable}
import json, pathlib, sys
args = sys.argv[1:]
sys.stdin.read()
pathlib.Path({str(record)!r}).write_text(json.dumps(args))
if '--output-last-message' in args:
    pathlib.Path(args[args.index('--output-last-message') + 1]).write_text('done')
rollouts = list(pathlib.Path({str(self.work)!r}).glob('codex/sessions/*/*/*/*.jsonl'))
for path in rollouts:  # Codex adds this run's cumulative totals to the thread before it exits.
    with path.open('a') as file:
        print(json.dumps(dict(type='token_usage_record', payload=dict(thread_token_usage=dict(
            input_tokens=250, output_tokens=25, cached_input_tokens=200, cache_write_input_tokens=0)))), file=file)
print(json.dumps(dict(type='thread.started', thread_id={THREAD!r})))
print(json.dumps(dict(type='turn.completed', usage=dict(input_tokens=250, output_tokens=25, cached_input_tokens=200, cache_write_input_tokens=0))))
""")
        mock.chmod(0o755)
        env = dict(os.environ, PATH=str(mock.parent) + os.pathsep + os.environ["PATH"])
        for host, command in (("claude", lane), ("codex", packaged)):
            # Without a choice or a key the client's default model applies, in every runner.
            advice = ([str(ROOT / "scripts/second-advisor.sh"), "--cd", str(self.repo)] if host == "claude"
                      else [*packaged[:2], "opinion", "--cd", str(self.repo)])
            for unresolved in (command, advice):
                result = subprocess.run(unresolved, input="do it", text=True, capture_output=True, env=env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn("--model", json.loads(record.read_text()))
                self.assertIn("WARN: no automatic model choice yet", result.stdout + result.stderr)
            self.rollout()
            result = subprocess.run([*command, "--resume", THREAD], input="fix it", text=True, capture_output=True, env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            args = json.loads(record.read_text())
            self.assertEqual(args[-3:], ["resume", THREAD, "-"])
            self.assertEqual(args[args.index("--model") + 1], "thread-model")
            self.assertIn("model_reasoning_effort=medium", args)
            self.assertLess(args.index("--sandbox"), args.index("resume"))
            self.assertIn(f"CODEX_THREAD_ID: {THREAD}", result.stdout + result.stderr)
            with a.connect() as db:
                task, = [row for row in a.tasks(db, a.scope_id(self.repo, host), 1)[0] if row["option"]["model"] == "thread-model"]
            self.assertEqual(task["tokens"], 165)
            record.unlink()
            refused = subprocess.run([*command, "--resume", THREAD, "--effort", "high"], input="fix it", text=True, capture_output=True, env=env)
            self.assertEqual(refused.returncode, 4)
            self.assertFalse(record.exists())
            next((self.work / "codex/sessions").rglob("*.jsonl")).unlink()


if __name__ == "__main__":
    unittest.main()
