from django.test import TestCase as DjangoTestCase
from django.urls import reverse

from .models import Story


class StoryViewTests(DjangoTestCase):
    def setUp(self):
        self.story = Story.objects.create(
            title="Login", description="User logs in", acceptance_criteria="Valid creds work\nBad creds fail"
        )

    def test_list(self):
        r = self.client.get(reverse("story_list"))
        self.assertContains(r, "Login")

    def test_create(self):
        r = self.client.post(
            reverse("story_create"),
            {"title": "Cart", "description": "Add items", "acceptance_criteria": "x"},
        )
        story = Story.objects.get(title="Cart")
        self.assertRedirects(r, reverse("story_detail", args=[story.pk]))

    def test_create_invalid(self):
        r = self.client.post(reverse("story_create"), {"title": "", "description": ""})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(Story.objects.count(), 1)

    def test_detail_splits_criteria(self):
        r = self.client.get(reverse("story_detail", args=[self.story.pk]))
        self.assertContains(r, "Bad creds fail")

    def test_edit_and_delete(self):
        self.client.post(
            reverse("story_edit", args=[self.story.pk]),
            {"title": "Login v2", "description": "d", "acceptance_criteria": ""},
        )
        self.story.refresh_from_db()
        self.assertEqual(self.story.title, "Login v2")
        self.client.post(reverse("story_delete", args=[self.story.pk]))
        self.assertEqual(Story.objects.count(), 0)
