from datetime import timedelta

from django.db import models
from django.utils import timezone


class Story(models.Model):
    title = models.CharField(max_length=200)
    description = models.TextField()
    acceptance_criteria = models.TextField(blank=True)
    test_environment = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name_plural = "stories"

    def __str__(self):
        return self.title


class TestCase(models.Model):
    class Type(models.TextChoices):
        POSITIVE = "positive", "Positive"
        NEGATIVE = "negative", "Negative"
        BOUNDARY = "boundary", "Boundary"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"

    __test__ = False  # stop pytest from collecting this model as a test class

    story = models.ForeignKey(Story, on_delete=models.CASCADE, related_name="test_cases")
    title = models.CharField(max_length=300)
    preconditions = models.TextField(blank=True)
    steps = models.JSONField(default=list)
    expected_result = models.TextField()
    type = models.CharField(max_length=10, choices=Type.choices, default=Type.POSITIVE)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    setup = models.JSONField(default=list, blank=True)  # requests that create the preconditions
    request = models.JSONField(default=dict, blank=True)  # the request under test and its checks
    script = models.TextField(blank=True)  # pytest code built from setup and request

    def __str__(self):
        return self.title


class TestRun(models.Model):
    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        RUNNING = "running", "Running"
        FINISHED = "finished", "Finished"
        FAILED = "failed", "Failed"

    class Analysis(models.TextChoices):
        PENDING = "pending", "Pending"
        DONE = "done", "Done"
        FAILED = "failed", "Failed"

    __test__ = False

    story = models.ForeignKey(Story, on_delete=models.CASCADE, related_name="runs")
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.QUEUED)
    repair_attempted = models.BooleanField(default=False)
    target_url = models.CharField(max_length=300, blank=True)
    script = models.TextField(blank=True)  # exactly what was approved when the run was requested
    repaired_script = models.TextField(blank=True)  # what ran after a successful repair
    repair_note = models.TextField(blank=True)  # what was repaired, or why it was not
    analysis_status = models.CharField(max_length=10, choices=Analysis.choices, blank=True)
    analysis_requested_at = models.DateTimeField(null=True, blank=True)
    analysis_error = models.TextField(blank=True)
    summary = models.TextField(blank=True)  # the analyzer's overview of the whole run
    output = models.TextField(blank=True)  # pytest's own output
    error = models.TextField(blank=True)  # why the run as a whole did not finish

    class Meta:
        ordering = ["-started_at"]

    def __str__(self):
        return f"Run {self.pk} of {self.story}"

    @property
    def is_active(self):
        return self.status in (self.Status.QUEUED, self.Status.RUNNING)

    @property
    def is_analyzing(self):
        # A worker that stopped halfway must not leave the page waiting for ever.
        return (
            self.analysis_status == self.Analysis.PENDING
            and self.analysis_requested_at is not None
            and self.analysis_requested_at > timezone.now() - timedelta(minutes=15)
        )

    def unexplained(self):
        return self.results.exclude(outcome=TestResult.Outcome.PASS).filter(failure_summary="")

    def counts(self):
        outcomes = [r.outcome for r in self.results.all()]
        return {o.value: outcomes.count(o.value) for o in TestResult.Outcome}


class TestResult(models.Model):
    class Outcome(models.TextChoices):
        PASS = "pass", "Pass"
        FAIL = "fail", "Fail"
        ERROR = "error", "Error"

    class Cause(models.TextChoices):
        APP_DEFECT = "app_defect", "Probably a bug in the app"
        TEST_PROBLEM = "test_problem", "Probably a problem in the test"
        ENVIRONMENT = "environment", "Probably the test environment"
        UNCLEAR = "unclear", "Cause unclear"

    __test__ = False

    run = models.ForeignKey(TestRun, on_delete=models.CASCADE, related_name="results")
    test_case = models.ForeignKey(TestCase, on_delete=models.CASCADE, related_name="results")
    outcome = models.CharField(max_length=10, choices=Outcome.choices)
    log = models.TextField(blank=True)
    failure_summary = models.TextField(blank=True)
    cause_type = models.CharField(max_length=20, choices=Cause.choices, blank=True)
    likely_cause = models.TextField(blank=True)
    next_step = models.TextField(blank=True)
    # For the runnable rate: the script was broken at the end, or was broken until it was repaired.
    script_error = models.BooleanField(default=False)
    repaired = models.BooleanField(default=False)

    def __str__(self):
        return f"{self.test_case} -> {self.outcome}"


class Evaluation(models.Model):
    """A saved report from `manage.py evaluate`. See evaluation.py for its contents."""

    created_at = models.DateTimeField(auto_now_add=True)
    name = models.CharField(max_length=200)
    model = models.CharField(max_length=100)
    report = models.JSONField()

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.name
