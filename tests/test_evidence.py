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
        signals.add("tests", "pytest a", "1 failed", False)
        signals.add("edits", None, None, True)
        signals.add("tests", "pytest b", "1 passed", True)
        self.assertEqual(signals.status(), "failed")
        signals.add("tests", "pytest a", "1 passed", True)
        self.assertEqual(signals.status(), "recovered")
        signals.add("edits", None, None, True)
        self.assertEqual(signals.status(), "inconclusive")
