from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase as DjangoTestCase
from django.urls import reverse
from django.utils import timezone

from .analyzer import MAX_LOG, RunAnalysis, build_prompt
from .llm import GenerationError
from .models import Story, TestCase, TestResult, TestRun
from .tasks import analyze_run, request_analysis


def explanation(result, **kwargs):
    return {"id": result.pk, "what_happened": "Got 200, expected 400.", "cause_type": "app_defect",
            "likely_cause": "Probably the minimum length.", "next_step": "Check the length rule.", **kwargs}


@patch("stories.analyzer.ask")
class AnalyzerTests(DjangoTestCase):
    def setUp(self):
        self.story = Story.objects.create(title="Login", description="d", acceptance_criteria="8 characters")
        self.run_ = TestRun.objects.create(story=self.story, status="finished")
        self.passed = self.result("valid login", "pass")
        self.failed = self.result("short password", "fail", log="E assert 200 == 400")

    def result(self, title, outcome, log=""):
        case = TestCase.objects.create(story=self.story, title=title, expected_result="x")
        return TestResult.objects.create(run=self.run_, test_case=case, outcome=outcome, log=log)

    def analyze(self):
        request_analysis(self.run_)
        analyze_run(self.run_.pk)
        self.run_.refresh_from_db()
        self.failed.refresh_from_db()

    def page(self):
        return self.client.get(reverse("run_detail", args=[self.run_.pk]))

    def test_explains_failures(self, ask):
        ask.return_value = RunAnalysis(overview="One bug.", failures=[explanation(self.failed)])
        self.analyze()
        self.assertEqual((self.run_.analysis_status, self.run_.summary), ("done", "One bug."))
        self.assertEqual(self.failed.cause_type, "app_defect")
        for text in ("One bug.", "Probably a bug in the app", "Check the length rule."):
            self.assertContains(self.page(), text)
        self.assertNotContains(self.page(), "Explain ")

    def test_prompt_has_the_evidence(self, ask):
        self.failed.log = "start" + "x" * 9000 + "end"
        prompt = build_prompt(self.run_, [self.failed])
        for text in ("8 characters", "valid login", "short password", "start", "end"):
            self.assertIn(text, prompt)
        self.assertLess(len(prompt), MAX_LOG + 2000)

    def test_made_up_and_repeated_ids_are_ignored(self, ask):
        ask.return_value = RunAnalysis(overview="o", failures=[
            explanation(self.failed), explanation(self.failed, what_happened="again"),
            explanation(self.passed), explanation(self.failed, id=99999),
        ])
        self.analyze()
        self.passed.refresh_from_db()
        self.assertEqual((self.failed.failure_summary, self.passed.failure_summary), ("Got 200, expected 400.", ""))

    def test_passing_run_is_not_sent(self, ask):
        self.failed.delete()
        with patch("stories.tasks.analyze_run.delay") as delay:
            request_analysis(self.run_)
        delay.assert_not_called()
        self.assertNotContains(self.page(), "What went wrong")

    def test_gemini_failure_can_be_retried(self, ask):
        ask.side_effect = GenerationError("Gemini is busy right now.")
        self.analyze()
        self.assertContains(self.page(), "Gemini is busy right now.")
        self.assertContains(self.page(), "Explain failures")
        ask.side_effect = None
        ask.return_value = RunAnalysis(overview="One bug.", failures=[explanation(self.failed)])
        self.client.post(reverse("run_analyze", args=[self.run_.pk]))
        analyze_run(self.run_.pk)
        self.assertContains(self.page(), "One bug.")
        self.assertNotContains(self.page(), "busy")

    def test_no_second_request_while_one_is_pending(self, ask):
        request_analysis(self.run_)
        with patch("stories.tasks.analyze_run.delay") as delay:
            self.client.post(reverse("run_analyze", args=[self.run_.pk]))
            delay.assert_not_called()
            TestRun.objects.update(analysis_requested_at=timezone.now() - timedelta(hours=1))
            self.client.post(reverse("run_analyze", args=[self.run_.pk]))
            delay.assert_called_once()
