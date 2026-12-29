import json
import re
from types import SimpleNamespace
from unittest.mock import patch

from django.conf import settings
from django.test import SimpleTestCase, override_settings
from django.test import TestCase as DjangoTestCase
from django.urls import reverse

from . import stats
from .forms import StoryForm
from .llm import GenerationError
from .models import Evaluation, Story, TestCase, TestResult, TestRun
from .suggestions import COMMON_CHECKS, STARTERS, StoryDraft

DRAFT = StoryDraft(title="Cancel an order", description="As a customer...", checks=["Works"], environment="",
                   please_check=["Is the address POST /api/cancel?"])


class HomeTests(DjangoTestCase):
    def test_shows_measured_numbers_only_when_there_are_some(self):
        self.assertNotContains(self.client.get(reverse("home")), "planted bugs found")
        suite = {"tests": 4, "caught": {"no_token": ["a"], "locked_403": []}, "false_alarms": [], "run_seconds": 1,
                 "runnable_before": 4, "runnable_after": 4}
        Evaluation.objects.create(name="e", model="m", report={"suites": [suite], "repair": [], "reviewed": False})
        self.assertContains(self.client.get(reverse("home")), "of 2 planted bugs found")

    @override_settings(DEBUG=False)
    def test_design_files_are_served_with_debug_off(self):
        for name in ("app.css", "app.js", "story-form.js"):
            self.assertEqual(self.client.get(f"/static/{name}").status_code, 200, name)


class StoryFormTests(DjangoTestCase):
    def test_every_example_can_be_saved(self):
        for s in STARTERS:
            form = StoryForm({"title": s["title"], "description": s["description"],
                              "acceptance_criteria": "\n".join(s["checks"]), "test_environment": s["environment"]})
            self.assertTrue(form.is_valid(), s["name"])
            self.assertGreaterEqual(len(s["checks"]), 3)
        self.assertEqual(len(COMMON_CHECKS), len(set(COMMON_CHECKS)))

    def test_login_example_link_fills_the_form(self):
        page = self.client.get(reverse("story_create") + "?start=login")
        self.assertContains(page, 'value="User login"')
        self.assertContains(page, "POST /test/users")

    def test_draft_is_returned_and_nothing_is_saved(self):
        with patch("stories.suggestions.ask", return_value=DRAFT) as ask:
            r = self.client.post(reverse("story_draft"), {"idea": "cancel an order"})
        self.assertEqual((r.status_code, r.json()["title"]), (200, "Cancel an order"))
        self.assertIn("cancel an order", ask.call_args.args[1])
        self.assertFalse(Story.objects.exists())

    def test_draft_problems_are_explained(self):
        self.assertEqual(self.client.post(reverse("story_draft"), {"idea": " "}).status_code, 400)
        self.assertEqual(self.client.post(reverse("story_draft"), {"idea": "x" * 1001}).status_code, 400)
        with patch("stories.suggestions.ask", side_effect=GenerationError("Gemini is busy.")):
            r = self.client.post(reverse("story_draft"), {"idea": "x"})
        self.assertEqual(r.status_code, 503)
        self.assertIn("Gemini is busy.", r.json()["error"])

    def test_save_and_create_tests(self):
        data = {"title": "Cart", "description": "d"}
        with patch("stories.views.generate_test_cases", return_value=[1, 2]) as generate:
            self.client.post(reverse("story_create"), data)
            generate.assert_not_called()
            r = self.client.post(reverse("story_create"), {**data, "then": "generate"}, follow=True)
        self.assertContains(r, "Generated 2 test cases")

    def test_story_is_kept_when_gemini_fails(self):
        with patch("stories.views.generate_test_cases", side_effect=GenerationError("Gemini is busy.")):
            r = self.client.post(reverse("story_create"), {"title": "Cart", "description": "d", "then": "generate"}, follow=True)
        self.assertContains(r, "Gemini is busy.")
        self.assertTrue(Story.objects.filter(title="Cart").exists())


class GuidanceTests(DjangoTestCase):
    """The dashboard's briefing and next steps, from an empty site to a failing test."""

    def titles(self):
        return [s["title"] for s in stats.overview()["next_steps"]]

    def test_next_step_follows_the_story(self):
        self.assertEqual(self.titles(), ["Create your first story"])
        story = Story.objects.create(title="Login", description="d")
        self.assertEqual(self.titles(), ["Create test cases for Login"])
        case = TestCase.objects.create(story=story, title="c", expected_result="x")
        self.assertEqual(self.titles(), ["Refresh the test cases of Login"])
        self.assertContains(self.client.get(reverse("story_detail", args=[story.pk])), "1 test case cannot run yet")
        case.script, case.request = "x", {"method": "GET"}
        case.save()
        self.assertEqual(self.titles(), ["Review 1 test case in Login"])
        case.status = "approved"
        case.save()
        self.assertEqual(self.titles(), ["Run the tests of Login"])
        run = TestRun.objects.create(story=story, status="finished")
        result = TestResult.objects.create(run=run, test_case=case, outcome="fail")
        self.assertEqual(self.titles(), ["Look at 1 test in Login"])
        self.assertContains(self.client.get(reverse("dashboard")), "0 of 1 tests passed")
        result.outcome = "pass"
        result.save()
        self.assertEqual(self.titles(), [])
        self.assertContains(self.client.get(reverse("dashboard")), "Your one test passed")


class BriefingTests(SimpleTestCase):
    def test_wording(self):
        story = [SimpleNamespace()]
        self.assertIn("Nothing to report yet", stats.briefing([], 0, 0, 0))
        self.assertIn("You have 1 story,", stats.briefing(story, 0, 0, 0))
        self.assertIn("2 tests need a look", stats.briefing(story, 3, 5, 2))
        self.assertIn("1 test needs a look", stats.briefing(story, 4, 5, 1))


class ThemeTests(DjangoTestCase):
    """The menu, the colours and the moving backgrounds live in three files that must agree."""

    def test_every_theme_has_a_button_colours_and_a_background(self):
        page = self.client.get(reverse("home")).content.decode()
        themes = json.loads(re.search(r"const THEMES = (\[.*?\])", page)[1])
        css = (settings.BASE_DIR / "static/app.css").read_text(encoding="utf-8")
        script = (settings.BASE_DIR / "static/app.js").read_text(encoding="utf-8")
        self.assertEqual(themes, re.findall(r'<button type="button" data-theme="(\w+)"', page))
        for theme in themes:
            with self.subTest(theme=theme):
                self.assertIn(f"\n    {theme}() {{", script)
                if theme != themes[0]:  # the first theme is the plain :root block
                    self.assertIn(f':root[data-theme="{theme}"] {{', css)
