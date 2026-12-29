import json
from unittest.mock import patch

from django.test import SimpleTestCase
from django.test import TestCase as DjangoTestCase
from django.urls import reverse

from .builder import build_suite
from .llm import GenerationError
from .models import Story, TestCase, TestRun
from .repair import RepairedScript, RepairRejected, check_repair
from .tasks import execute_run
from .test_runner import sample_app

GOOD = '''import os

import requests

BASE_URL = os.environ.get("BASE_URL", "")


def send(path):
    return requests.get(BASE_URL + path)


def test_1_a():
    setup_step("/x")
    response = send("/a")
    assert response.status_code == 200
    assert "ok" in response.text


def test_2_b():
    response = send("/b")
    assert response.status_code == 400
'''
# The quote missing here breaks test_1_a, and with it the whole file.
BROKEN = GOOD.replace('send("/a")', 'send("/a)')


class CheckRepairTests(SimpleTestCase):
    def assertRejected(self, old, new):
        with self.assertRaises(RepairRejected):
            check_repair(old, new)

    def test_accepts_the_fix(self):
        check_repair(BROKEN, GOOD)

    def test_accepts_a_missing_import(self):
        check_repair(GOOD.replace("import requests\n", ""), GOOD)

    def test_accepts_a_fixed_check(self):
        check_repair(GOOD.replace("== 200", "== 200)"), GOOD)

    def test_rejects_anything_else(self):
        changes = {
            "still broken": BROKEN,
            "weaker check": GOOD.replace("== 200", "!= 500"),
            "dropped check": GOOD.replace('    assert "ok" in response.text\n', ""),
            "dropped setup": GOOD.replace('    setup_step("/x")\n', ""),
            "early return": GOOD.replace('    setup_step("/x")\n', '    setup_step("/x")\n    return\n'),
            "skip call": GOOD.replace('response = send("/a")', 'response = pytest.skip("x")'),
            "skip decorator": GOOD.replace("def test_1_a", "@pytest.mark.skip\ndef test_1_a"),
            "renamed": GOOD.replace("test_1_a", "check_1_a"),
            "removed": GOOD.split("def test_2_b")[0],
            "redefined": GOOD + "\n\ndef test_1_a():\n    pass\n",
            "working test changed": GOOD.replace("== 400", "== 401"),
            "helper changed": GOOD.replace("return requests.get(BASE_URL + path)", "return None"),
            "code at the top": GOOD.replace("BASE_URL =", "print(1)\nBASE_URL ="),
            "code at the end": GOOD + "\n\nprint(1)\n",
            "other import": GOOD.replace("import requests", "import requests\nimport subprocess"),
        }
        for label, new in changes.items():
            with self.subTest(label):
                self.assertRejected(BROKEN, new)


@patch("stories.repair.ask")
class RepairRunTests(DjangoTestCase):
    def setUp(self):
        self.story = Story.objects.create(title="Login", description="d")
        self.good = self.case("ok", "ValidPass123", 200)
        self.bug = self.case("short", "abcdefg", 400)  # a planted bug
        self.script = build_suite([self.good, self.bug])

    def case(self, title, password, expected):
        body = json.dumps({"email": f"{title}@example.com", "password": password})
        return TestCase.objects.create(
            story=self.story, title=title, expected_result="x", status="approved",
            setup=[{"method": "POST", "path": "/test/users", "body": body, "expected_status": 201}],
            request={"method": "POST", "path": "/api/login", "body": body, "expected_status": expected,
                     "expected_text": [], "expected_keys": []},
        )

    def execute(self, script):
        with sample_app() as url:
            run = TestRun.objects.create(story=self.story, target_url=url, script=script)
            execute_run(run.pk)
        run.refresh_from_db()
        return run, {r.test_case.title: r for r in run.results.select_related("test_case")}

    def test_failed_checks_are_never_repaired(self, ask):
        run, results = self.execute(self.script)
        ask.assert_not_called()
        self.assertFalse(run.repair_attempted)
        self.assertEqual(results["short"].outcome, "fail")

    def test_syntax_error_is_repaired_once(self, ask):
        ask.return_value = RepairedScript(script=self.script, explanation="Closed a bracket.")
        run, results = self.execute(self.script.replace("== 200, response.text", "== 200), response.text"))
        ask.assert_called_once()
        self.assertIn("SyntaxError", ask.call_args.args[1])
        self.assertEqual((run.status, run.repair_note), ("finished", "Closed a bracket."), run.output)
        self.assertEqual([results[t].outcome for t in ("ok", "short")], ["pass", "fail"])
        self.assertTrue(results["ok"].repaired)
        page = self.client.get(reverse("run_detail", args=[run.pk]))
        self.assertContains(page, "repaired by AI")
        self.assertContains(page, "+    assert response.status_code == 200, response.text")

    def test_missing_import_is_repaired(self, ask):
        ask.return_value = RepairedScript(script=self.script, explanation="Added the import.")
        run, results = self.execute(self.script.replace("import requests\n", ""))
        self.assertIn("NameError", ask.call_args.args[1])
        self.assertEqual(results["ok"].outcome, "pass", run.output)

    def test_refused_repair_is_not_run(self, ask):
        ask.return_value = RepairedScript(script=self.script.replace("== 400", "== 200"), explanation="x")
        run, results = self.execute(self.script.replace("== 200, response.text", "== 200), response.text"))
        self.assertEqual((run.status, run.repaired_script), ("failed", ""))
        self.assertIn("which was not broken", run.repair_note)
        self.assertTrue(results["ok"].script_error)

    def test_gemini_failure_keeps_the_first_results(self, ask):
        ask.side_effect = GenerationError("Gemini is busy right now.")
        run, results = self.execute(self.script.replace("import requests\n", ""))
        self.assertIn("busy", run.repair_note)
        self.assertEqual((run.status, results["ok"].outcome), ("finished", "error"))

    def test_second_failure_is_not_repaired_again(self, ask):
        broken = self.script.replace("import requests\n", "")
        ask.return_value = RepairedScript(script=broken, explanation="Nothing changed.")
        _, results = self.execute(broken)
        ask.assert_called_once()
        self.assertTrue(results["ok"].script_error)
        self.assertFalse(results["ok"].repaired)
