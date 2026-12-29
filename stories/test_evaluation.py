import json
from io import StringIO
from unittest.mock import patch

from django.core.management import CommandError, call_command
from django.test import SimpleTestCase
from django.test import TestCase as DjangoTestCase
from django.urls import reverse

from sample_app.app import BUGS, LoginApp

from .builder import build_suite, function_name
from .evaluation import FAULTS, evaluate_repair, generate_with_retries
from .llm import GenerationError
from .models import Evaluation, Story, TestCase
from .repair import RepairedScript, RepairRejected, check_repair

GOOD = "ValidPass123"


def replay(bugs):
    """The answers to a fixed set of logins that together touch every rule."""
    app = LoginApp(bugs)
    app.create_user({"email": "a@x.com", "password": GOOD})
    app.create_user({"email": "lock@x.com", "password": GOOD})
    logins = [
        ("a@x.com", GOOD), ("a@x.com", "WrongPass123"), ("a@x.com", GOOD.lower()), ("a@x.com", GOOD[:8] + "zzzz"),
        ("nobody@x.com", GOOD), (None, GOOD), ("a@x.com", None), ("no-at-sign", GOOD),
    ]
    for length in (7, 8, 64, 65):
        app.create_user({"email": f"{length}@x.com", "password": "p" * length})
        logins.append((f"{length}@x.com", "p" * length))
    logins += [("lock@x.com", "WrongPass123")] * 6 + [("lock@x.com", GOOD)]
    answers = []
    for email, password in logins:
        status, body = app.login({"email": email, "password": password})
        answers.append((status, body.get("message"), "token" in body))
    return answers


class SampleAppTests(SimpleTestCase):
    def test_correct_app_follows_the_requirement(self):
        self.assertEqual(
            [a[0] for a in replay(())],
            [200, 401, 401, 401, 401, 400, 400, 400] + [400, 200, 200, 400] + [401] * 5 + [423, 423],
        )

    def test_every_bug_changes_behaviour_in_its_own_way(self):
        seen = {str(replay(())): "correct"}
        for bug in BUGS:
            answers = str(replay([bug]))
            self.assertNotIn(answers, seen, bug)
            seen[answers] = bug


class NameRepairTests(SimpleTestCase):
    OLD = "import requests\n\n\ndef test_1_a():\n    response = 1\n    assert resposne == 1\n"
    FIXED = OLD.replace("resposne", "response")

    def test_misspelled_name_may_be_fixed(self):
        check_repair(self.OLD, self.FIXED, {"resposne"})

    def test_nothing_else_may_change_with_it(self):
        changes = [
            self.FIXED.replace("== 1", "== 2"),
            self.OLD.replace("resposne", "unknown"),
            self.FIXED.replace("assert response == 1", "pass"),
        ]
        for new in changes:
            with self.subTest(new), self.assertRaises(RepairRejected):
                check_repair(self.OLD, new, {"resposne"})

    def test_python_must_have_reported_the_name(self):
        with self.assertRaises(RepairRejected):
            check_repair(self.OLD, self.FIXED)


class EvaluationTests(DjangoTestCase):
    def setUp(self):
        self.story = Story.objects.create(title="Login", description="d")

    def case(self, title, password, expected, story=None):
        body = json.dumps({"email": f"{title.replace(' ', '')}@x.com", "password": password})
        return TestCase.objects.create(
            story=story or self.story, title=title, expected_result="x", status="approved",
            setup=[{"method": "POST", "path": "/test/users", "body": body, "expected_status": 201}],
            request={"method": "POST", "path": "/api/login", "body": body, "expected_status": expected,
                     "expected_text": [], "expected_keys": []},
        )

    def evaluate(self, *args):
        call_command("evaluate", *args, stdout=StringIO())
        return Evaluation.objects.get()

    def test_scores_approved_tests(self):
        self.case("short", "p" * 7, 400)
        self.case("wrong expectation", GOOD, 500)
        evaluation = self.evaluate("--story", str(self.story.pk))
        suite = evaluation.report["suites"][0]
        self.assertEqual([b for b, titles in suite["caught"].items() if titles], ["accepts_7_characters"])
        self.assertEqual([a["title"] for a in suite["false_alarms"]], ["wrong expectation"])
        self.assertEqual((suite["runnable_before"], suite["runnable_after"]), (2, 2))
        page = self.client.get(reverse("evaluation_detail", args=[evaluation.pk]))
        self.assertContains(page, f"1 of {len(BUGS)}")
        self.assertContains(self.client.get(reverse("evaluation_list")), "50% false alarms")

    def test_generated_suites_leave_no_story_behind(self):
        with patch("stories.evaluation.generate_test_cases", lambda story: [self.case("ok", GOOD, 200, story)]):
            report = self.evaluate("--suites", "2").report
        self.assertEqual((len(report["suites"]), Story.objects.count()), (2, 1))

    def test_failed_generation_leaves_no_story_behind(self):
        with patch("stories.evaluation.generate_test_cases", side_effect=GenerationError("no key")):
            with self.assertRaisesMessage(CommandError, "no key"):
                call_command("evaluate", stdout=StringIO())
        self.assertEqual(Story.objects.count(), 1)

    def test_busy_gemini_is_retried(self):
        with (
            self.settings(GEMINI_API_KEY="k"),
            patch("stories.evaluation.generate_test_cases", side_effect=[GenerationError("busy"), ["case"]]),
            patch("stories.evaluation.time.sleep") as sleep,
        ):
            self.assertEqual(generate_with_retries(self.story, lambda text: None), ["case"])
        sleep.assert_called_once()

    def test_every_fault_breaks_the_script_and_can_be_repaired(self):
        cases = [self.case("ok", GOOD, 200), self.case("short", "p" * 7, 400)]
        script = build_suite(cases)
        with patch("stories.repair.ask", return_value=RepairedScript(script=script, explanation="x")):
            rows = evaluate_repair(script, [function_name(c) for c in cases])
        self.assertEqual([r["fault"] for r in rows], list(FAULTS))
        for row in rows:
            self.assertLess(row["before"], 2, row)
            self.assertEqual(row["after"], 2, row)

    def test_empty_page(self):
        self.assertContains(self.client.get(reverse("evaluation_list")), "No evaluations yet")
