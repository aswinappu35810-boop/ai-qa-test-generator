"""Numbers for the dashboard. Nothing here loads logs or scripts."""

from django.db.models import Count, Q
from django.urls import reverse

from .models import Story, TestCase, TestResult, TestRun

Outcome = TestResult.Outcome
OUTCOMES = (  # fixed order, from the bottom of a column upwards; the colours are in app.css
    (Outcome.PASS, "Passed", "", "var(--pass)"),
    (Outcome.FAIL, "Failed", "bad", "var(--fail)"),
    (Outcome.ERROR, "Errors", "warn", "var(--error)"),
)
CHART_RUNS = 20
CHART_HEIGHT = 160
RECENT = 10


def percent(part: int, whole: int) -> int | None:
    """Rounded, but 100 and 0 only when that is exactly true."""
    if not whole:
        return None
    value = round(100 * part / whole)
    if value == 100 and part < whole:
        return 99
    if value == 0 and part:
        return 1
    return value


def runs_with_counts(story: Story | None = None):
    runs = TestRun.objects.select_related("story").defer("script", "repaired_script", "output")
    if story is not None:
        runs = runs.filter(story=story)
    return runs.annotate(
        n_pass=Count("results", filter=Q(results__outcome=Outcome.PASS)),
        n_fail=Count("results", filter=Q(results__outcome=Outcome.FAIL)),
        n_error=Count("results", filter=Q(results__outcome=Outcome.ERROR)),
        n_total=Count("results"),
    ).order_by("-started_at", "-pk")


def runnable_rate(results) -> dict:
    """Share of executed tests without a script error, before and after the repair step."""
    counts = results.aggregate(
        total=Count("pk"),
        broken=Count("pk", filter=Q(script_error=True)),
        repaired=Count("pk", filter=Q(repaired=True)),
    )
    total, broken, repaired = counts["total"], counts["broken"], counts["repaired"]
    return {
        "total": total,
        "repaired": repaired,
        "before": percent(total - broken - repaired, total),
        "after": percent(total - broken, total),
    }


def axis_ticks(highest: int) -> list[int]:
    """Whole-number ticks from 0, at most five, ending at or above `highest`."""
    step = next(m * 10**e for e in range(10) for m in (1, 2, 5) if highest <= 4 * m * 10**e)
    return list(range(0, highest + step, step)) if highest % step else list(range(0, highest + 1, step))


def chart(runs) -> dict | None:
    """Columns for the most recent runs that have results, oldest first."""
    runs = [r for r in runs if r.n_total][:CHART_RUNS][::-1]
    if not runs:
        return None
    ticks = axis_ticks(max(r.n_total for r in runs))
    scale = CHART_HEIGHT / ticks[-1]
    columns = []
    for run in runs:
        counts = {Outcome.PASS: run.n_pass, Outcome.FAIL: run.n_fail, Outcome.ERROR: run.n_error}
        segments = [
            {"height": max(2, round(counts[key] * scale) - 2), "color": color}
            for key, _, _, color in OUTCOMES
            if counts[key]
        ]
        segments[-1]["top"] = True
        columns.append({"run": run, "segments": segments[::-1]})
    return {
        "columns": columns,
        "height": CHART_HEIGHT,
        "ticks": [{"value": t, "bottom": round(t * scale)} for t in ticks],
        "legend": [{"label": label, "icon": icon, "color": color} for _, label, icon, color in OUTCOMES],
    }


def case_history(story: Story) -> list[dict]:
    """Each test that has run: how often it passed and its latest outcomes, worst first."""
    rows = {}
    results = (
        TestResult.objects.filter(run__story=story)
        .order_by("run__started_at", "run_id")
        .values_list("test_case_id", "test_case__title", "outcome", "run_id")
    )
    for case_id, title, outcome, run_id in results:
        row = rows.setdefault(case_id, {"id": case_id, "title": title, "outcomes": []})
        row["outcomes"].append({"outcome": outcome, "run": run_id})
    for row in rows.values():
        values = [o["outcome"] for o in row["outcomes"]]
        row["runs"] = len(values)
        row["pass_rate"] = percent(values.count(Outcome.PASS), len(values))
        row["mixed"] = len(set(values)) > 1
        row["recent"] = row["outcomes"][-RECENT:]
    return sorted(rows.values(), key=lambda r: (r["pass_rate"], r["title"]))


def open_failures(run_ids):
    """Tests that did not pass in the given runs."""
    return (
        TestResult.objects.filter(run__in=run_ids)
        .exclude(outcome=Outcome.PASS)
        .select_related("test_case", "run__story")
        .defer("log", "run__script", "run__repaired_script", "run__output")
        .order_by("run__story__title", "test_case_id")
    )


def story_dashboard(story: Story) -> dict:
    runs = list(runs_with_counts(story))
    latest = next((r for r in runs if r.n_total), None)
    return {
        "story": story,
        "runs": runs,
        "latest": latest,
        "pass_rate": percent(latest.n_pass, latest.n_total) if latest else None,
        "runnable": runnable_rate(TestResult.objects.filter(run__story=story)),
        "chart": chart(runs),
        "cases": case_history(story),
    }


def next_steps(stories, failures) -> list[dict]:
    """What the user could do now, most useful first. Plain rules, no AI."""
    if not stories:
        return [{
            "title": "Create your first story",
            "text": "Pick a ready-made example. It takes about a minute.",
            "url": reverse("story_create"),
        }]
    steps = []
    broken = {}
    for result in failures:
        broken.setdefault(result.run_id, []).append(result)
    for run_id, results in broken.items():
        steps.append({
            "title": f"Look at {len(results)} test{'s' if len(results) > 1 else ''} in {results[0].run.story.title}",
            "text": "Not passing in the latest run. Open it to see what went wrong.",
            "url": reverse("run_detail", args=[run_id]),
        })
    for story in stories:
        page = reverse("story_detail", args=[story.pk])
        if not story.n_cases:
            steps.append({"title": f"Create test cases for {story.title}", "text": "The story is written. Gemini can plan its tests now.", "url": page})
        elif story.n_scripts < story.n_cases and not story.n_approved:
            steps.append({"title": f"Refresh the test cases of {story.title}", "text": "Some have no script, so they cannot run. Regenerate them.", "url": page})
        elif story.n_pending:
            steps.append({"title": f"Review {story.n_pending} test case{'s' if story.n_pending > 1 else ''} in {story.title}", "text": "Only approved cases can run.", "url": page})
        elif story.n_approved and not story.latest:
            steps.append({"title": f"Run the tests of {story.title}", "text": f"{story.n_approved} approved and never run.", "url": page})
    return steps[:4]


def briefing(stories, passed, total, n_failures) -> str:
    """One or two sentences that say how things stand."""
    if not stories:
        return "Nothing to report yet. Once you create a story and run its tests, this page shows how they are doing."
    if not total:
        n = len(stories)
        return f"You have {n} stor{'ies' if n > 1 else 'y'}, but no tests have run yet. The steps below get you to a first result."
    if not n_failures:
        which = f"All {total} tests" if total > 1 else "Your one test"
        return f"{which} passed in the latest run. Run again whenever your app changes."
    verb = "tests need" if n_failures > 1 else "test needs"
    return f"{passed} of {total} tests passed the last time they ran. {n_failures} {verb} a look."


def overview() -> dict:
    latest = {}
    runs = list(runs_with_counts())
    for run in runs:
        if run.n_total:
            latest.setdefault(run.story_id, run)
    stories = list(
        Story.objects.annotate(
            n_cases=Count("test_cases"),
            n_approved=Count("test_cases", filter=Q(test_cases__status=TestCase.Status.APPROVED)),
            n_pending=Count("test_cases", filter=Q(test_cases__status=TestCase.Status.PENDING)),
            n_scripts=Count("test_cases", filter=~Q(test_cases__script="")),
        )
    )
    for story in stories:
        story.latest = latest.get(story.pk)
        story.pass_rate = percent(story.latest.n_pass, story.latest.n_total) if story.latest else None
    passed = sum(r.n_pass for r in latest.values())
    total = sum(r.n_total for r in latest.values())
    failures = list(open_failures([r.pk for r in latest.values()]))
    return {
        "briefing": briefing(stories, passed, total, len(failures)),
        "next_steps": next_steps(stories, failures),
        "chart": chart(runs),
        "latest_run": next(iter(runs), None),
        "n_runs": len(runs),
        "n_fail": sum(r.n_fail for r in latest.values()),
        "n_error": sum(r.n_error for r in latest.values()),
        "stories": stories,
        "n_cases": sum(s.n_cases for s in stories),
        "n_approved": sum(s.n_approved for s in stories),
        "passed": passed,
        "total": total,
        "pass_rate": percent(passed, total),
        "runnable": runnable_rate(TestResult.objects.all()),
        "failures": failures,
    }
