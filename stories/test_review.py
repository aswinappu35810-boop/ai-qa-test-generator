import json

from django.test import TestCase as DjangoTestCase
from django.urls import reverse

from .generator import build_prompt
from .models import Story, TestCase


REQUEST = json.dumps({"method": "POST", "path": "/api/login", "body": "", "expected_status": 401,
                      "expected_text": [], "expected_keys": []})


class ReviewTests(DjangoTestCase):
    def setUp(self):
        self.story = Story.objects.create(title="Login", description="d")
        self.case = TestCase.objects.create(
            story=self.story, title="c1", steps=["a", "b"], expected_result="x", script="old"
        )

    def post_status(self, status):
        return self.client.post(reverse("case_set_status", args=[self.case.pk]), {"status": status})

    def test_approve_reject_undo(self):
        for status in ("approved", "rejected", "pending"):
            r = self.post_status(status)
            self.assertEqual(r.status_code, 302)
            self.case.refresh_from_db()
            self.assertEqual(self.case.status, status)

    def test_unknown_status(self):
        self.assertEqual(self.post_status("done").status_code, 400)

    def test_status_needs_post(self):
        r = self.client.get(reverse("case_set_status", args=[self.case.pk]))
        self.assertEqual(r.status_code, 405)

    def test_edit_approves_and_rebuilds_script(self):
        url = reverse("case_edit", args=[self.case.pk])
        self.assertContains(self.client.get(url), "a\nb")
        self.client.post(url, {"title": "new", "type": "negative", "preconditions": "",
                               "steps": "one\n\n two ", "expected_result": "y",
                               "setup": "[]", "request": REQUEST})
        self.case.refresh_from_db()
        self.assertEqual(
            (self.case.title, self.case.steps, self.case.status),
            ("new", ["one", "two"], "approved"),
        )
        self.assertIn("== 401", self.case.script)

    def test_edit_needs_a_step(self):
        r = self.client.post(reverse("case_edit", args=[self.case.pk]),
                             {"title": "n", "type": "negative", "steps": "  ", "expected_result": "y"})
        self.assertEqual(r.status_code, 200)
        self.case.refresh_from_db()
        self.assertEqual(self.case.title, "c1")

    def test_approve_all_leaves_rejected(self):
        rejected = TestCase.objects.create(story=self.story, title="c2", expected_result="x", status="rejected")
        self.client.post(reverse("story_approve_all", args=[self.story.pk]))
        self.case.refresh_from_db()
        rejected.refresh_from_db()
        self.assertEqual((self.case.status, rejected.status), ("approved", "rejected"))

    def test_prompt_lists_only_reviewed_cases(self):
        self.assertNotIn("c1", build_prompt(self.story))
        self.post_status("rejected")
        self.assertIn("- c1", build_prompt(self.story))
