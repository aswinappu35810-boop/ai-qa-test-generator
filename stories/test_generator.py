from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase as DjangoTestCase
from django.test import override_settings
from django.urls import reverse

from .generator import generate_test_cases
from .llm import GenerationError
from .models import Story, TestCase
from .schemas import GeneratedSuite


def suite(title="Valid login"):
    return GeneratedSuite(
        test_cases=[
            {"title": title, "preconditions": "", "steps": ["POST /api/login"],
             "expected_result": "200", "type": "positive", "setup": [],
             "request": {"method": "POST", "path": "/api/login", "body": "{}", "expected_status": 200,
                         "expected_text": [], "expected_keys": ["token"]}}
        ]
    )


def reply(parsed, status="completed"):
    text = parsed.model_dump_json() if parsed else '{"test_cases": []}'
    return SimpleNamespace(output_text=text, status=status)


class ApiError(Exception):
    status_code = 429


@override_settings(GEMINI_API_KEY="test-key")
@patch("stories.llm.genai.Client")
class GeneratorTests(DjangoTestCase):
    def setUp(self):
        self.story = Story.objects.create(title="Login", description="d")

    def test_saves_pending_cases(self, client):
        client.return_value.interactions.create.return_value = reply(suite())
        generate_test_cases(self.story)
        case = self.story.test_cases.get()
        self.assertEqual((case.title, case.status), ("Valid login", "pending"))

    def test_regenerate_keeps_reviewed_cases(self, client):
        for status in ("approved", "rejected", "pending"):
            TestCase.objects.create(story=self.story, title=status, expected_result="x", status=status)
        client.return_value.interactions.create.return_value = reply(suite("New"))
        generate_test_cases(self.story)
        self.assertEqual(
            set(self.story.test_cases.values_list("title", flat=True)), {"approved", "rejected", "New"}
        )

    def test_retries_invalid_output_once(self, client):
        parse = client.return_value.interactions.create
        parse.side_effect = [reply(None), reply(suite())]
        generate_test_cases(self.story)
        self.assertEqual(parse.call_count, 2)

    def test_gives_up_and_keeps_existing_cases(self, client):
        TestCase.objects.create(story=self.story, title="old", expected_result="x")
        client.return_value.interactions.create.side_effect = [reply(None), reply(None)]
        with self.assertRaises(GenerationError):
            generate_test_cases(self.story)
        self.assertEqual(self.story.test_cases.get().title, "old")

    def test_truncated_response(self, client):
        client.return_value.interactions.create.return_value = reply(None, "incomplete")
        with self.assertRaisesMessage(GenerationError, "cut off"):
            generate_test_cases(self.story)

    def test_rate_limit(self, client):
        client.return_value.interactions.create.side_effect = ApiError()
        with self.assertRaisesMessage(GenerationError, "free-tier limit"):
            generate_test_cases(self.story)

    @override_settings(GEMINI_API_KEY="")
    def test_missing_key(self, client):
        with self.assertRaisesMessage(GenerationError, "GEMINI_API_KEY"):
            generate_test_cases(self.story)
        client.assert_not_called()

    def test_view_shows_cases(self, client):
        client.return_value.interactions.create.return_value = reply(suite())
        r = self.client.post(reverse("story_generate", args=[self.story.pk]), follow=True)
        self.assertContains(r, "Generated 1 test cases.")
        self.assertContains(r, "Valid login")

    def test_view_rejects_get(self, client):
        r = self.client.get(reverse("story_generate", args=[self.story.pk]))
        self.assertEqual(r.status_code, 405)
        client.assert_not_called()
