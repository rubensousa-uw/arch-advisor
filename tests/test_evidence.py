"""Conservative local execution evidence. No command in a fixture is run."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"codex/scripts"))
from classification import classify, difficulty
from evidence import command_kind, Signals, verdict


class EvidenceTests(unittest.TestCase):
    def test_questions_and_composite_prompts(self):
        for prompt, expected in (
                ("Podes por favor verificar os testes de Python?", "direct-tests-python"),
                ("Seria possível corrigir o problema?", "direct-implementation"),
                ("Would you mind taking a second opinion?", "direct-review"),
                ("Why is the build broken?", "direct-analysis"),
                ("Como corrigir a aplicação?", "direct-analysis"),
                ("Let's implement this and run tests", "direct-implementation"),
                ("Faz commit e push das alterações", "direct-version-control"),
                ("Publica no GitHub", "direct-version-control"),
                ("Can you push these changes?", "direct-version-control"),
                ("Olá!", "direct-general")):
            with self.subTest(prompt=prompt):
                role, context = classify(prompt)
                self.assertEqual(context, expected)
                self.assertEqual(difficulty(prompt, role) == "unknown", context == "direct-general")

    def test_literal_commands(self):
        for cmd in (["/bin/zsh", "-lc", "TEST=1 python3 -B -m unittest discover -s tests -q"],
                    ["pytest"], "cd dir && npm test", "rtk bypass go test ./...", "rtk npm test", "npx jest"):
            self.assertEqual(command_kind(cmd), "tests")
        for cmd in ("echo pytest", "python3 -c 'print(1)'", "pytest || true", "pytest; echo ok",
                    "echo ok && pytest", "npm test | tee file", "pytest $(echo foo)", "pytest &"):
            self.assertIsNone(command_kind(cmd))
        self.assertEqual(command_kind("rtk read a"), "reads")
        self.assertEqual(command_kind("rtk git diff"), "reviews")

    def test_more_literal_runners(self):
        for command in ("node --test", ["node", "--test", "file.js"], "npm run test:unit",
                        "pnpm exec vitest run", "npx -y playwright test", "bunx jest", "deno test",
                        "env CI=1 uv run pytest", "ENV=1 rtk bypass pytest", "./mvnw test", "gradle test", "mocha"):
            self.assertEqual(command_kind(command), "tests", command)
        for command in ("node file --test", "node --test && true", ["pytest", "&&", "true"],
                        "npm run contest", "pytest --collect-only", "cargo test --no-run", "vitest --help"):
            self.assertIsNone(command_kind(command), command)

    def test_real_summaries_and_incomplete_or_contradictory_evidence(self):
        for output in ("ℹ tests 1\nℹ pass 1\nℹ fail 0", "# tests 2\n# suites 0\n# pass 1\n# fail 0\n# skipped 1",
                       "Tests run: 4, Failures: 0, Errors: 0, Skipped: 1", "OK (2 tests, 4 assertions)",
                       "Executed 2 tests, with 0 failures", "Passed! - Failed: 0, Passed: 3, Skipped: 0, Total: 3",
                       "3 examples, 0 failures", "3 examples, 0 failures, 2 pending", "Failed: 0, Passed: 3", "Tests: 2 passed, 2 total",
                       "test result: ok. 1 passed; 0 failed", "===== 5 passed in 1.7s =====",
                       "ok | 1 passed | 0 failed", " 1 pass\n 0 fail"):
            self.assertEqual(verdict(output, True), "passed", output)
            self.assertEqual(verdict(output, False), "inconclusive", output)
        for output in ("# tests 2\n# pass 1\n# fail 1", "ℹ tests 1\nℹ pass 0\nℹ fail 1", "2 examples, 1 failure",
                       "Tests run: 2, Failures: 1, Errors: 0, Skipped: 0", "1 passed, 1 failed"):
            self.assertEqual(verdict(output, False), "failed", output)
            self.assertEqual(verdict(output, True), "inconclusive", output)
        for output in ("# tests 0\n# pass 1\n# fail 0", "# tests 1\n# pass 1", "PASS",
                       "ℹ tests 2\nℹ pass 1\nℹ fail 0\nℹ cancelled 1", "Test Suites: 1 passed\nTests: 0 total",
                       "Tests run: 1, Failures: 0, Errors: 0, Skipped: 1", "1 passed\ninterrupted",
                       "expected 1 passed", "Failed: 0, Passed: 3, Skipped: 0, Total: 0", "Tests: 1 passed, 0 total",
                       "3 examples, 0 failures, 3 pending", "Tests: 3 passed, 1 total", "Failed: 0, Passed: 3, Skipped: 1, Total: 3"):
            self.assertEqual(verdict(output, True), "inconclusive", output)

    def test_evidence_requires_a_matching_summary_and_completion(self):
        for output, code, result in (("3 passed", True, "passed"), ("Ran 2 tests in 0s\n\nOK", True, "passed"),
                                     ("1 failed", False, "failed"), ("1 failed", True, "inconclusive"),
                                     ("Ran 0 tests in 0s\nOK", True, "inconclusive"),
                                     ("OK (skipped=1)", True, "inconclusive"),
                                     ("ok   example/package   0.123s", True, "passed"),
                                     ("Ran 1 test in 0s\nOK (skipped=1)", True, "inconclusive"),
                                     ("1 passed", None, "inconclusive"), ("", True, "inconclusive"),
                                     ("command not found", False, "inconclusive")):
            self.assertEqual(verdict(output, code), result)
        signals = Signals()
        signals.add("tests", "pytest a", "1 passed", None)
        signals.add("tests", "pytest a", "1 passed", True)
        self.assertEqual(signals.status(), "inconclusive")
        signals = Signals()
        signals.add("tests", "pytest a", "1 failed", False)
        signals.add("edits", None, None, True)
        signals.add("tests", "pytest b", "1 passed", True)
        self.assertEqual(signals.status(), "failed")
        signals.add("tests", "pytest a", "1 passed", True)
        self.assertEqual(signals.status(), "recovered")
        patch = ["apply_patch", "*** Begin Patch\n+value = 1;\n*** End Patch"]
        signals.add(command_kind(patch), patch, None, True)
        self.assertEqual(signals.status(), "inconclusive")
