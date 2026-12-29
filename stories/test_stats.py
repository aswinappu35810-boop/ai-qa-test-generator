from django.test import TestCase as DjangoTestCase
from django.urls import reverse

from . import stats
from .models import Story, TestCase, TestResult, TestRun


class StatsTests(DjangoTestCase):
    def setUp(self):
        self.story = Story.objects.create(title="Login", description="d")
        self.a, self.b = (
            TestCase.objects.create(story=self.story, title=t, expected_result="x", status="approved")
            for t in ("case a", "case b")
        )

    def run_(self, *outcomes, story=None, **kwargs):
        run = TestRun.objects.create(story=story or self.story, status="finished")
        for case, outcome in zip((self.a, self.b), outcomes):
            TestResult.objects.create(run=run, test_case=case, outcome=outcome, **kwargs)
        return run

    def test_percent_never_rounds_up_to_perfect(self):
        self.assertEqual([stats.percent(*x) for x in ((0, 0), (999, 1000), (1, 1000), (2, 2), (0, 5), (1, 3))],
                         [None, 99, 1, 100, 0, 33])

    def test_axis_ticks_cover_the_highest_value(self):
        for highest in (1, 3, 4, 5, 18, 21, 40, 41, 99, 100, 1234):
            ticks = stats.axis_ticks(highest)
            self.assertGreaterEqual(ticks[-1], highest)
            self.assertLessEqual(len(ticks), 5)
            self.assertEqual(ticks[0], 0)

    def test_latest_run_with_results_counts(self):
        self.run_("fail", "fail")
        run = self.run_("pass", "fail")
        TestRun.objects.create(story=self.story, status="failed", error="Nothing is answering")
        data = stats.overview()
        self.assertEqual((data["passed"], data["total"], data["pass_rate"]), (1, 2, 50))
        self.assertEqual([r.test_case.title for r in data["failures"]], ["case b"])
        story = stats.story_dashboard(self.story)
        self.assertEqual((story["latest"], len(story["runs"]), len(story["chart"]["columns"])), (run, 3, 2))

    def test_runnable_rate_before_and_after_repair(self):
        self.run_("pass", "fail")
        self.run_("pass", repaired=True)
        self.run_("error", script_error=True)
        rate = stats.story_dashboard(self.story)["runnable"]
        self.assertEqual((rate["before"], rate["after"], rate["repaired"]), (50, 75, 1))

    def test_case_history_is_worst_first(self):
        self.run_("pass", "pass")
        self.run_("pass", "fail")
        worst, best = stats.case_history(self.story)
        self.assertEqual((worst["title"], worst["pass_rate"], worst["mixed"]), ("case b", 50, True))
        self.assertEqual([o["outcome"] for o in worst["recent"]], ["pass", "fail"])
        self.assertFalse(best["mixed"])

    def test_chart_shows_the_newest_runs_oldest_first(self):
        runs = [self.run_("pass") for _ in range(stats.CHART_RUNS + 3)]
        shown = [c["run"] for c in stats.story_dashboard(self.story)["chart"]["columns"]]
        self.assertEqual(shown, runs[3:])

    def test_pages(self):
        other = Story.objects.create(title="Empty", description="d")
        for pk in (self.story.pk, other.pk):
            self.assertContains(self.client.get(reverse("story_history", args=[pk])), "No runs yet")
        self.run_("pass", "fail")
        self.assertContains(self.client.get(reverse("dashboard")), "1 of 2 in the latest runs")
        self.assertContains(self.client.get(reverse("story_history", args=[self.story.pk])), "Results per run")

    def test_dashboard_queries_do_not_grow_with_stories(self):
        def count():
            with self.assertNumQueries(4):
                self.client.get(reverse("dashboard"))
        self.run_("pass", "fail")
        count()
        for i in range(3):
            self.run_("fail", story=Story.objects.create(title=str(i), description="d"))
        count()
