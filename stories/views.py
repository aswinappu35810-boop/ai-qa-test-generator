import difflib
import logging
from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.http import HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import stats, suggestions
from .builder import build_script, build_suite, can_build
from .evaluation import summarize
from .forms import StoryForm, TestCaseForm
from .generator import generate_test_cases
from .llm import GenerationError
from .models import Evaluation, Story, TestCase, TestRun
from .tasks import STALE_AFTER, execute_run, request_analysis

logger = logging.getLogger(__name__)


MAX_IDEA = 1000


def home(request):
    evaluation = Evaluation.objects.filter(report__reviewed=False).first()
    return render(request, "home.html", {
        "evaluation": evaluation, "s": evaluation and summarize(evaluation), "n_examples": len(suggestions.STARTERS)})


def story_list(request):
    status = TestCase.Status
    stories = Story.objects.annotate(
        n_cases=Count("test_cases"),
        n_pending=Count("test_cases", filter=Q(test_cases__status=status.PENDING)),
        n_approved=Count("test_cases", filter=Q(test_cases__status=status.APPROVED)),
    )
    return render(request, "stories/story_list.html", {"stories": stories})


def dashboard(request):
    return render(request, "stories/dashboard.html", stats.overview())


def evaluation_list(request):
    evaluations = [(e, summarize(e)) for e in Evaluation.objects.all()[:50]]
    return render(request, "stories/evaluation_list.html", {"evaluations": evaluations})


def evaluation_detail(request, pk):
    evaluation = get_object_or_404(Evaluation, pk=pk)
    return render(request, "stories/evaluation_detail.html", {"evaluation": evaluation, "s": summarize(evaluation)})


def story_history(request, pk):
    context = stats.story_dashboard(get_object_or_404(Story, pk=pk))
    context["page"] = Paginator(context["runs"], 25).get_page(request.GET.get("page"))
    return render(request, "stories/story_history.html", context)


def _story_form(request, form, heading):
    if request.method == "POST" and form.is_valid():
        story = form.save()
        if request.POST.get("then") == "generate":
            _generate(request, story)
        return redirect("story_detail", pk=story.pk)
    context = {
        "form": form,
        "heading": heading,
        "starters": suggestions.STARTERS,
        "help": {
            "starters": suggestions.STARTERS,
            "common": suggestions.COMMON_CHECKS,
            "hints": suggestions.ENVIRONMENT_HINTS,
        },
    }
    return render(request, "stories/story_form.html", context)


def story_create(request):
    initial = {}
    if request.GET.get("start") == "login":
        s = suggestions.STARTERS[0]
        initial = {
            "title": s["title"],
            "description": s["description"],
            "acceptance_criteria": "\n".join(s["checks"]),
            "test_environment": s["environment"],
        }
    return _story_form(request, StoryForm(request.POST or None, initial=initial), "New story")


@require_POST
def story_draft(request):
    """Gemini turns a rough idea into a filled-in form. Nothing is saved."""
    idea = request.POST.get("idea", "").strip()
    if not idea or len(idea) > MAX_IDEA:
        return JsonResponse({"error": f"Describe your idea in 1 to {MAX_IDEA} characters."}, status=400)
    try:
        draft = suggestions.draft_story(idea)
    except GenerationError as e:
        return JsonResponse({"error": f"{e} You can also start from an example."}, status=503)
    return JsonResponse(draft.model_dump())


def story_edit(request, pk):
    story = get_object_or_404(Story, pk=pk)
    return _story_form(request, StoryForm(request.POST or None, instance=story), "Edit story")


def _progress(story, counts, has_runs) -> list[dict]:
    """The five steps shown on a story: what is done and what comes next."""
    done = [True, any(counts.values()), counts["approved"] > 0 and not counts["pending"], has_runs]
    names = ["Describe it", "Create test cases", "Review them", "Run them", "Read the results"]
    now = done.index(False) if False in done else len(done)
    return [{"name": n, "state": "done" if i < now else "now" if i == now else ""} for i, n in enumerate(names)]


def story_detail(request, pk):
    story = get_object_or_404(Story, pk=pk)
    counts = {s.value: story.test_cases.filter(status=s).count() for s in TestCase.Status}
    cases = list(story.test_cases.order_by("pk"))
    runs = story.runs.prefetch_related("results")[:10]
    return render(
        request,
        "stories/story_detail.html",
        {
            "story": story,
            "criteria": [c for c in story.acceptance_criteria.splitlines() if c.strip()],
            "cases": cases,
            "counts": counts,
            "runs": runs,
            "steps": _progress(story, counts, bool(runs)),
            "n_without_script": sum(not can_build(c) for c in cases),
        },
    )


def _generate(request, story):
    try:
        cases = generate_test_cases(story)
    except GenerationError as e:
        messages.error(request, str(e))
    else:
        messages.success(request, f"Generated {len(cases)} test cases. Read them and approve the ones you agree with.")


@require_POST
def story_generate(request, pk):
    story = get_object_or_404(Story, pk=pk)
    _generate(request, story)
    return redirect("story_detail", pk=story.pk)


def _back_to_case(case):
    return redirect(f"{reverse('story_detail', args=[case.story_id])}#case-{case.pk}")


@require_POST
def case_set_status(request, pk):
    case = get_object_or_404(TestCase, pk=pk)
    status = request.POST.get("status")
    if status not in TestCase.Status.values:
        return HttpResponseBadRequest("Unknown status")
    case.status = status
    case.save(update_fields=["status"])
    return _back_to_case(case)


def case_edit(request, pk):
    case = get_object_or_404(TestCase, pk=pk)
    form = TestCaseForm(request.POST or None, instance=case)
    if request.method == "POST" and form.is_valid():
        case = form.save(commit=False)
        # Saving is a human review. A script built from the old text is stale.
        case.status = TestCase.Status.APPROVED
        case.script = build_script(case)
        case.save()
        return _back_to_case(case)
    return render(request, "stories/case_form.html", {"form": form, "case": case})


@require_POST
def story_approve_all(request, pk):
    story = get_object_or_404(Story, pk=pk)
    n = story.test_cases.filter(status=TestCase.Status.PENDING).update(status=TestCase.Status.APPROVED)
    messages.success(request, f"Approved {n} pending test case(s).")
    return redirect("story_detail", pk=story.pk)


def _runnable_cases(story):
    return [c for c in story.test_cases.filter(status=TestCase.Status.APPROVED).order_by("pk") if can_build(c)]


@require_POST
def story_run(request, pk):
    story = get_object_or_404(Story, pk=pk)
    cases = _runnable_cases(story)
    if not cases:
        messages.error(request, "Approve at least one test case that has a script.")
        return redirect("story_detail", pk=story.pk)

    # A worker that was stopped mid-run leaves its run marked as running.
    cutoff = timezone.now() - timedelta(seconds=STALE_AFTER)
    story.runs.filter(status=TestRun.Status.RUNNING, started_at__lt=cutoff).update(
        status=TestRun.Status.FAILED, finished_at=timezone.now(), error="The worker stopped during this run."
    )
    active = story.runs.filter(status__in=[TestRun.Status.QUEUED, TestRun.Status.RUNNING]).first()
    if active:
        messages.error(request, "This story already has a run in progress.")
        return redirect("run_detail", pk=active.pk)

    run = TestRun.objects.create(story=story, target_url=settings.TEST_TARGET_URL, script=build_suite(cases))
    try:
        execute_run.delay(run.pk)
    except Exception:  # the error type depends on the broker
        logger.exception("Could not queue run %s", run.pk)
        run.status = TestRun.Status.FAILED
        run.finished_at = timezone.now()
        run.error = "Could not reach the task queue. Check CELERY_BROKER_URL."
        run.save()
    return redirect("run_detail", pk=run.pk)


def run_detail(request, pk):
    run = get_object_or_404(TestRun.objects.select_related("story"), pk=pk)
    results = run.results.select_related("test_case").order_by("test_case_id")
    changes = difflib.unified_diff(
        run.script.splitlines(), run.repaired_script.splitlines(), "approved", "repaired", lineterm="", n=2
    )
    return render(
        request,
        "stories/run_detail.html",
        {
            "run": run,
            "results": results,
            "counts": run.counts(),
            "can_explain": not run.is_active and not run.is_analyzing and run.unexplained().exists(),
            "repair_diff": "\n".join(changes) if run.repaired_script else "",
        },
    )


@require_POST
def run_analyze(request, pk):
    run = get_object_or_404(TestRun, pk=pk)
    if not run.is_active and not run.is_analyzing:
        request_analysis(run)
    return redirect("run_detail", pk=run.pk)


def story_script(request, pk):
    """The pytest file for the approved cases, shown as plain text."""
    story = get_object_or_404(Story, pk=pk)
    cases = _runnable_cases(story)
    if not cases:
        messages.error(request, "Approve at least one test case that has a script.")
        return redirect("story_detail", pk=story.pk)
    return HttpResponse(build_suite(cases), content_type="text/plain; charset=utf-8")


def story_delete(request, pk):
    story = get_object_or_404(Story, pk=pk)
    if request.method == "POST":
        story.delete()
        return redirect("story_list")
    return render(request, "stories/story_confirm_delete.html", {"story": story})
