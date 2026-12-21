"""Lifecycle, privacy and offline recommendation tests. No model calls."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "codex/scripts"))
import adaptive
import observe


class ObserverTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        env = patch.dict(os.environ, ARCH_ADVISOR_STATE_DIR=str(self.work/"local"),
                         CODEX_HOME=str(self.work/"codex"), CLAUDE_CONFIG_DIR=str(self.work/"claude"),
                         XDG_CONFIG_HOME=str(self.work/"profile"), ARCH_ADVISOR_TELEMETRY="1", ARCH_ADVISOR_REFRESH="0",
                         ARCH_ADVISOR_NESTED="0")
        env.start()
        self.addCleanup(env.stop)

    def event(self, host, session="private-session"):
        path = self.work / host / ("projects" if host == "claude" else "sessions") / (session+".jsonl")
        path.parent.mkdir(exist_ok=True, parents=True)
        path.touch()
        event = dict(session_id=session, cwd=str(self.work), transcript_path=str(path),
                     hook_event_name="UserPromptSubmit", prompt="corrige private-prompt")
        if host == "codex":
            event.update(turn_id="id", model="codex-model")
        return event, path

    def rows(self, host):
        with adaptive.connect() as db:
            return adaptive.tasks(db, adaptive.scope_id(self.work, host), 30)[0]

    def test_installed_shape_hooks_both_hosts(self):
        for host in ("claude", "codex"):
            base = ROOT if host == "claude" else ROOT / "codex"
            hooks = json.loads((base/"hooks/hooks.json").read_text())["hooks"]
            event, path = self.event(host)
            def run(**fields):
                data = dict(event, **fields)
                command = hooks[data["hook_event_name"]][0]["hooks"][0]["command"]
                result = subprocess.run(command, shell=True, cwd=self.work,
                    env=dict(os.environ, CLAUDE_PLUGIN_ROOT=str(base)), text=True,
                    input=json.dumps(data), capture_output=True, check=True)
                self.assertEqual(result.stdout+result.stderr, "")
            if host == "claude":
                item = dict(type="assistant", effort="high", sessionId=event["session_id"],
                    message=dict(id="msg1", model="claude-model", content="private-response",
                                 usage=dict(input_tokens=2, cache_read_input_tokens=6, cache_creation_input_tokens=0, output_tokens=5)))
                path.write_text(json.dumps(dict(item, message=dict(item["message"], id="prior")))+"\n")
                lines = [item, item, dict(item, isSidechain=True)]
            else:
                path.write_text(json.dumps(dict(type="turn_context", payload=dict(
                    model="codex-model", turn_id="id", effort="high")))+"\n")
                lines = [dict(type="token_usage_record", payload=dict(
                    turn_id=turn, turn_token_usage=dict(total_tokens=n)))
                    for turn, n in (("id", 1), ("id", 13), ("unrelated", 99))]
            run()
            with path.open("a") as stream:
                for line in lines:
                    print(json.dumps(line), file=stream)
            run(hook_event_name="Stop")
            run(hook_event_name="Stop")
            row, = self.rows(host)
            self.assertEqual((row["role"], row["context"]), ("routine", "direct-implementation"))
            self.assertEqual(row["option"], dict(provider=host, model=host+"-model", effort="high"))
            self.assertEqual((row["tokens"], row["outcome"]), (13, "unknown"))
            run(prompt="Funcionou!", turn_id="next")
            run(hook_event_name="Stop", turn_id="next")
            row, = self.rows(host)
            self.assertEqual(row["outcome"], "accepted")
            self.assertNotIn(b"private-", (self.work/"local/history.sqlite3").read_bytes())

    def test_direct_evidence_isolation_recovery_and_feedback_both_clients(self):
        for host in ("codex", "claude"):
            event, path = self.event(host)
            event.update(prompt="Podes verificar se os testes passam?", model="A", effort="high")
            for attempt, passed in enumerate((False, True)):
                if attempt:
                    event.update(prompt="tenta de novo", model="B")
                    if host == "codex":
                        event.update(turn_id="retry")
                output = "2 passed" if passed else "1 failed"
                cmd = "pytest private-target"
                if host == "codex":
                    def item(turn, key, status, code, text):
                        return dict(type="event_msg", payload=dict(type="item_completed", turn_id=turn,
                            item=dict(id=key, type="CommandExecution", command=["zsh", "-lc", cmd],
                                      status=status, exit_code=code, aggregated_output=text)))
                    lines = [item("other", "x", "completed", 0, "4 passed"),
                             item(event["turn_id"], "y", "completed" if passed else "failed", int(not passed), output)]
                    stale = item(event["turn_id"], "prior", "completed", 0, "3 passed")
                else:
                    def call(key, **extra):
                        return dict(type="assistant", sessionId=event["session_id"], **extra,
                                    message=dict(id=key, model=event["model"], content=[dict(type="tool_use",
                                        id=key, name="Bash", input=dict(command=cmd))]))
                    def result(key, **extra):
                        return dict(type="user", sessionId=event["session_id"], **extra,
                                    message=dict(content=[dict(type="tool_result", tool_use_id=key,
                                                               content=output, is_error=not passed)]))
                    stale = call("prior")
                    lines = [result("prior"), call("side", isSidechain=True), result("side"),
                             dict(call("wrong"), sessionId="other"), result("wrong"), call("good"), result("good")]
                with path.open("a") as stream:
                    print(json.dumps(stale), file=stream)
                observe.handle(host, event)
                with path.open("a") as stream:
                    for line in lines + lines:
                        print(json.dumps(line), file=stream)
                for _ in range(2):
                    observe.handle(host, dict(event, hook_event_name="Stop"))
                row, = self.rows(host)
                self.assertEqual((row["technical_status"], row["signals"]["tests"]),
                                 ("recovered" if passed else "failed", attempt+1))
                if not attempt:
                    self.assertEqual(row["outcome"], "unknown")
                    adaptive.feedback(self.work, host, row["task_id"], "rejected", "review:1")
            self.assertEqual((row["outcome"], row["attempts"], row["escalations"]), ("rejected", 2, 1))
            report = adaptive.report(self.work, host, adaptive.build_parser(host))
            segment, = report["categories"][0]["segments"]
            self.assertEqual(segment["technical_results"], {"recovered": 1})
            self.assertEqual(segment["first_pass_accepted"], 0)
            self.assertNotIn(b"private-", (self.work/"local/history.sqlite3").read_bytes())

    def test_direct_rejection_then_retry_and_explicit_reassessment(self):
        event, path = self.event("codex")
        for i, prompt in enumerate(("Run the tests", "não funcionou", "try again", "it worked")):
            event.update(prompt=prompt, turn_id=str(i))
            observe.handle("codex", event)
            observe.handle("codex", dict(event, hook_event_name="Stop"))
            row, = self.rows("codex")
            self.assertEqual(row["outcome"], ("unknown", "rejected", "rejected", "accepted")[i])
        self.assertEqual(row["attempts"], 2)
        observe.handle("codex", dict(event, turn_id="1", prompt="não funcionou"))
        self.assertEqual(self.rows("codex")[0]["outcome"], "accepted")

    def test_verdict_with_continuation_retry_and_manual_priority(self):
        for host, negative, positive in (
                ("claude", "Não funcionou, tenta novamente. Corrige o teste.", "Funcionou, obrigado! Agora testa em Python."),
                ("codex", "That didn’t work. Please try again.", "It worked, thanks! Now run the Python tests.")):
            event, path = self.event(host)
            event.update(model="A", effort="high")
            def submit(i, text):
                if host == "codex":
                    event["turn_id"] = str(i)
                event["prompt"] = text
                for _ in range(2):
                    observe.handle(host, event)
                for _ in range(2):
                    observe.handle(host, dict(event, hook_event_name="Stop"))
            submit(1, "Fix private-issue")
            submit(2, negative)
            row, = self.rows(host)
            self.assertEqual((row["outcome"], row["attempts"]), ("rejected", 2))
            submit(3, positive)
            original, next_task = self.rows(host)
            self.assertEqual((original["outcome"], original["attempts"]), ("accepted", 2))
            self.assertEqual((next_task["context"], next_task["outcome"]), ("direct-tests-python", "unknown"))
            adaptive.feedback(self.work, host, next_task["task_id"], "accepted", "review:manual")
            submit(4, negative)
            submit(5, "Não funcionou! Agora faz commit.")
            original, retry, final = self.rows(host)
            self.assertEqual((retry["attempts"], retry["outcome"], retry["evidence"]), (2, "accepted", "review:manual"))
            self.assertEqual(final["context"], "direct-version-control")
            self.assertNotIn(b"private-", (self.work/"local/history.sqlite3").read_bytes())

    def test_ambiguous_feedback_and_foreign_or_expired_verdict(self):
        event, path = self.event("codex")
        for i, prompt in enumerate(("Fix it please", "Funcionou?", "ok", "faz commit", "funcionou mas falha",
                                    "Funcionou, mas falha", "Thanks!", "It worked. Still broken.", "Try again?")):
            event.update(prompt=prompt, turn_id=str(i))
            observe.handle("codex", event)
            observe.handle("codex", dict(event, hook_event_name="Stop"))
        for fields in (dict(session_id="other"), dict(cwd=str(self.work/"other"))):
            observe.handle("codex", dict(event, prompt="Funcionou", turn_id="foreign", **fields))
        with patch.object(observe.time, "time", return_value=observe.time.time()+86401):
            observe.handle("codex", dict(event, prompt="Funcionou! Agora testa em Python.", turn_id="expired"))
            observe.handle("codex", dict(event, hook_event_name="Stop", turn_id="expired"))
        rows = self.rows("codex")
        self.assertTrue(all(r["outcome"] == "unknown" for r in rows))
        self.assertEqual(rows[-1]["context"], "direct-tests-python")

    def test_specific_corrections_keep_the_original_task(self):
        event, path = self.event("codex")
        for i, prompt in enumerate(("Implement a feature", "ainda falha no Codex",
                                    "Continua a dar erro quando abro o Claude",
                                    "Não funcionou, corrige a implementação", "Ainda não funciona, investiga")):
            event.update(prompt=prompt, turn_id=str(i))
            observe.handle("codex", event)
            observe.handle("codex", dict(event, hook_event_name="Stop"))
        row, = self.rows("codex")
        self.assertEqual((row["attempts"], row["outcome"]), (5, "rejected"))

    def test_new_task_after_pronoun_and_after_acceptance(self):
        event, path = self.event("codex")
        for i, prompt in enumerate(("Run the tests", "Fix this typo in Python", "It worked! Now fix this typo in Python")):
            event.update(prompt=prompt, turn_id=str(i))
            observe.handle("codex", event)
            observe.handle("codex", dict(event, hook_event_name="Stop"))
        initial, first, second = self.rows("codex")
        self.assertEqual((initial["outcome"], first["outcome"], second["outcome"]), ("unknown", "accepted", "unknown"))
        for row in (first, second):
            self.assertEqual((row["context"], row["difficulty"]), ("direct-implementation-python", "simple"))

    def test_duplicate_claude_correction_without_stable_transcript_offset(self):
        for session, prompt in (("absent", "That didn't work. Can you fix it?"),
                                ("growing", "Não funcionou. Podes corrigir isto?")):
            event, path = self.event("claude", session)
            event.update(model="A", prompt="Run the tests")
            if session == "absent":
                event.pop("transcript_path")
            observe.handle("claude", event)
            observe.handle("claude", dict(event, hook_event_name="Stop"))
            event.update(prompt=prompt)
            observe.handle("claude", event)
            path.write_text("{}\n")
            observe.handle("claude", event)
            observe.handle("claude", dict(event, hook_event_name="Stop"))
        rows = self.rows("claude")
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertEqual((row["outcome"], row["attempts"], row["context"]), ("rejected", 2, "direct-tests"))

    def test_codex_changed_command_is_inconclusive(self):
        event, path = self.event("codex")
        observe.handle("codex", event)
        start = dict(id="x", type="CommandExecution", command="pytest a")
        done = dict(start, command="pytest b", status="completed", exit_code=0, aggregated_output="1 passed")
        path.write_text("\n".join(json.dumps(dict(type="event_msg", payload=dict(turn_id="id", type=kind, item=item)))
                                   for kind, item in (("item_started", start), ("item_completed", done))))
        observe.handle("codex", dict(event, hook_event_name="Stop"))
        row, = self.rows("codex")
        self.assertEqual((row["technical_status"], row["signals"]["inconclusive"]), ("inconclusive", 1))

    def test_codex_pending_and_duplicate_node_items(self):
        event, path = self.event("codex")
        observe.handle("codex", event)
        def entry(item, action):
            return json.dumps(dict(type="event_msg", payload=dict(turn_id="id", type=action, item=item)))
        node = dict(id="x", type="CommandExecution", command=["node", "--test"])
        done = dict(node, status="completed", exitCode=0, aggregatedOutput="ℹ tests 1\nℹ pass 1\nℹ fail 0")
        path.write_text("\n".join([entry(node, "item_started"), entry(done, "item_completed"),
                                   entry(done, "item_completed"), entry(dict(node, id="y"), "item_started")]))
        observe.handle("codex", dict(event, hook_event_name="Stop"))
        row, = self.rows("codex")
        self.assertEqual((row["technical_status"], row["signals"]["passed"], row["signals"]["tests"]),
                         ("inconclusive", 1, 2))

    def test_claude_pending_test_prevents_pass(self):
        event, path = self.event("claude")
        event.update(model="A", effort="high")
        observe.handle("claude", event)
        uses = [dict(type="tool_use", id=i, name="Bash", input=dict(command="pytest "+i)) for i in ("a", "b")]
        result = dict(type="tool_result", tool_use_id="b", is_error=False, content="1 passed")
        with path.open("a") as stream:
            for kind, blocks in (("assistant", uses), ("user", [result])):
                print(json.dumps(dict(type=kind, sessionId=event["session_id"], message=dict(content=blocks))), file=stream)
        observe.handle("claude", dict(event, hook_event_name="Stop"))
        row, = self.rows("claude")
        self.assertEqual((row["technical_status"], row["signals"]["inconclusive"]), ("inconclusive", 1))

    def test_generic_refinement_and_failed_attempt_usage(self):
        event, path = self.event("codex")
        event.update(prompt="Podes tratar disto?", effort="high")
        observe.handle("codex", event)
        lines = [dict(type="event_msg", payload=dict(turn_id="id", type="item_completed",
                        item=dict(id="file", type="FileChange", status="completed"))),
                 dict(type="token_usage_record", payload=dict(turn_id="id",
                     turn_token_usage=dict(input_tokens=12, cached_input_tokens=7, output_tokens=4)))]
        with path.open("a") as stream:
            for line in lines:
                print(json.dumps(line), file=stream)
        observe.handle("codex", dict(event, hook_event_name="Interrupt"))
        row, = self.rows("codex")
        self.assertEqual((row["context"], row["difficulty"], row["intent_source"]),
                         ("direct-implementation", "standard", "edits"))
        self.assertEqual((row["interruptions"], row["technical_status"]), (1, "inconclusive"))
        observe.handle("codex", dict(event, turn_id="verdict", prompt="Funcionou!"))
        self.assertEqual(self.rows("codex")[0]["outcome"], "unknown")
        report = adaptive.report(self.work, "codex", adaptive.build_parser("codex"))
        self.assertEqual(report["excluded_turns"], [])
        item, = report["consumption"]
        self.assertEqual(item["resources"]["new_tokens"]["total"], 9)
        self.assertEqual(item["resources"]["uncached_input_tokens"]["total"], 5)

    def test_nested_opt_out_interruption_and_wrong_turn(self):
        event, path = self.event("codex")
        for flag, value in (("ARCH_ADVISOR_TELEMETRY", "0"), ("ARCH_ADVISOR_NESTED", "1")):
            with patch.dict(os.environ, {flag:value}):
                observe.handle("codex", event)
        self.assertFalse((self.work/"local").exists())
        observe.handle("codex", event)
        observe.handle("codex", dict(event, hook_event_name="Stop", turn_id="old"))
        observe.handle("codex", dict(event, hook_event_name="Interrupt"))
        observe.handle("codex", dict(event, hook_event_name="Stop"))
        self.assertEqual(self.rows("codex"), [])

    def test_unknown_results_only_support_timing_and_feedback_never_changes_session(self):
        event, path = self.event("codex")
        for i in range(20):
            event.update(turn_id=str(i), model="same")
            with patch.object(observe.time, "time", return_value=100000+i*200):
                observe.handle("codex", event)
            with path.open("a") as stream:
                print(json.dumps(dict(type="turn_context", payload=dict(turn_id=str(i),
                    model="same", effort="low" if i < 10 else "high"))), file=stream)
            with patch.object(observe.time, "time", return_value=100000+i*200+(5 if i<10 else 90)):
                message = observe.handle("codex", dict(event, hook_event_name="Stop"))
        self.assertIn("timing only", message)
        with patch.object(observe.time, "time", return_value=104000):
            report = adaptive.report(self.work, "codex", adaptive.build_parser("codex"))["categories"][0]
            self.assertEqual(report["unknown_outcomes"], 20)
            self.assertEqual(report["timing"]["action"], "evaluate_only")
            self.assertEqual(report["recommendation"]["action"], "collect")
            for i, row in enumerate(self.rows("codex")[:-1]):
                adaptive.feedback(self.work, "codex", row["task_id"],
                                  "accepted" if i < 10 else "rejected", "review")
            msg = observe.handle("codex", dict(event, turn_id="next", prompt="não funcionou"))
            self.assertIn("same (high) → same (low)", msg)
            self.assertFalse((self.work/".arch-advisor").exists())
            self.assertFalse(report.get("auto_applied"))


if __name__ == "__main__":
    unittest.main()
