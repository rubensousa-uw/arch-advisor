"""First-run model choice, update suggestions, task routing and thread resume. No model calls or network."""
import json
import os
from pathlib import Path
import re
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


def row(provider, model, effort, score, cost, strategy=None):
    return dict(option=dict(provider=provider, model=model, effort=effort), intelligence=score, strategy=strategy, cost_per_task_usd=cost)


class Base(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name).resolve()
        self.repo = self.work / "repo"
        (self.repo / ".git").mkdir(parents=True)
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
                     benchmark=dict(rows=rows, updated=time.time(), version=5, source="AA",
                                    thresholds={role: dict(min_percentile=1, min_intelligence=floor) for role, floor in floors.items()}))
        catalog.atomic_write(catalog.state_dir() / "catalog.json", json.dumps(value).encode())
        return value

    def chosen(self):
        return {role: autoselect.label(item) for role, item in autoselect.load()["roles"].items()}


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

    def test_later_data_only_suggests_new_models_and_update_can_be_undone(self):
        before = autoselect.first_run(self.cache())
        # A known model that becomes the winner is not a reason to interrupt.
        autoselect.first_run(self.cache(row("codex", "small", "xhigh", 49, .2)))
        self.assertEqual(autoselect.load(), before)
        self.assertEqual(autoselect.changes(catalog.read()), [])
        cache = self.cache(row("codex", "next", "low", 52, .3))
        self.assertEqual({item["role"] for item in autoselect.changes(cache)}, {"routine", "complex"})
        key, text = autoselect.notice(cache)
        self.assertIn("routine mid/medium → next/low (AA 52, $0.30/task)", text)
        self.assertEqual(self.chosen()["routine"], "mid/medium")
        with patch("builtins.print") as output:
            self.assertEqual(a.main(["--cd", str(self.repo), "models", "--update"]), 0)
        self.assertEqual(json.loads(output.call_args.args[0])["suggested"], [])
        self.assertEqual(self.chosen()["routine"], "next/low")
        autoselect.undo()
        self.assertEqual(self.chosen()["routine"], "mid/medium")
        self.assertEqual(autoselect.changes(catalog.read()), [])
        with self.assertRaises(ValueError):
            autoselect.undo()

    def test_removed_model_is_suggested_for_replacement(self):
        autoselect.first_run(self.cache())
        cache = self.cache(row("codex", "small", "xhigh", 49, .9))
        cache["benchmark"]["rows"] = [item for item in cache["benchmark"]["rows"] if item["option"]["model"] != "mid"]
        del cache["accounts"]["codex"]["models"]["mid"]
        self.assertEqual(autoselect.changes(cache)[0]["to"]["model"], "small")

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

    def test_collection_off_still_suggests_new_models_without_a_database(self):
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
             patch.object(catalog, "refresh", side_effect=lambda: autoselect.first_run(self.cache()) and {}) as refresh:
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
                ("ainda falha", "same lane with its CODEX_THREAD_ID"), ("tenta de novo", "failed twice"),
                ("escreve uma proposta para o cliente", "claude-sonnet-9 at effort low")):
            self.assertIn(expected, self.hint(prompt) or "", prompt)
        for prompt in ("o que faz esta função?", "faz commit e push", "corrige a gralha", "obrigado", "", "/model opus",
                       "verifica o email", "desenha a arquitectura", "<task-notification>fix it</task-notification>"):
            self.assertIsNone(self.hint(prompt), prompt)

    def test_scope_opt_out_pasted_text_and_codex_names(self):
        self.assertIsNone(self.hint("cria um evento", cwd=str(self.work)))
        self.assertIsNone(self.hint('<pasted_content id="1">\nfix the bug\n</pasted_content id="1">\nobrigado'))
        self.assertIsNone(self.hint("fix the bug", agent_id="x"))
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
    def rollout(self, totals=(100, 10, 80, 0), effort="medium"):
        folder = self.work / "codex/sessions/2026/12/23"
        folder.mkdir(parents=True, exist_ok=True)
        lines = [dict(type="turn_context", payload=dict(model="thread-model", effort=effort, cwd=str(self.repo)))]
        if totals:
            lines.append(dict(type="token_usage_record", payload=dict(thread_token_usage=dict(zip(threads.FIELDS, totals)))))
        (folder / f"rollout-2026-12-23T00-00-00-{THREAD}.jsonl").write_text("not json\n" + "\n".join(map(json.dumps, lines)) + "\n")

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
