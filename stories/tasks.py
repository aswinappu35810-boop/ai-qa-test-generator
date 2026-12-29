import logging
import re
import socket
from urllib.parse import urlsplit

from celery import shared_task
from django.conf import settings
from django.utils import timezone

from .analyzer import analyze
from .llm import GenerationError
from .models import TestCase, TestResult, TestRun
from .repair import repair_script
from .sandbox import SandboxError, SandboxResult, run_script

logger = logging.getLogger(__name__)

# Seconds after which a running run must have been abandoned: two test runs plus a slow repair.
STALE_AFTER = 2 * settings.TEST_RUN_TIMEOUT + 900

# How pytest reports a file it could not load.
LOAD_ERROR = re.compile(r"^E\s+(\w+\.)*(SyntaxError|IndentationError|TabError|ImportError|ModuleNotFoundError|NameError)\b", re.M)


def target_answers(url: str) -> bool:
    parts = urlsplit(url)
    try:
        with socket.create_connection((parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)), 5):
            return True
    except OSError:
        return False


def _finish(run: TestRun, status: str, error: str = "") -> None:
    run.status = status
    run.error = error
    run.finished_at = timezone.now()
    run.save()


@shared_task
def execute_run(run_id: int) -> None:
    # Claiming the run in one query means a message delivered twice runs once.
    claimed = TestRun.objects.filter(pk=run_id, status=TestRun.Status.QUEUED).update(
        status=TestRun.Status.RUNNING, started_at=timezone.now()
    )
    if not claimed:
        return
    run = TestRun.objects.get(pk=run_id)
    try:
        _execute(run)
    except SandboxError as e:
        _finish(run, TestRun.Status.FAILED, str(e))
    except Exception:
        logger.exception("Run %s crashed", run_id)
        _finish(run, TestRun.Status.FAILED, "The runner crashed. See the worker's log.")
    request_analysis(run)


def request_analysis(run: TestRun) -> None:
    """Queue the explanation as its own task, so the results show without waiting for Gemini."""
    if not run.unexplained().exists():
        return
    run.analysis_status = TestRun.Analysis.PENDING
    run.analysis_requested_at = timezone.now()
    run.analysis_error = ""
    run.save(update_fields=["analysis_status", "analysis_requested_at", "analysis_error"])
    try:
        analyze_run.delay(run.pk)
    except Exception:  # the error type depends on the broker
        logger.exception("Could not queue the analysis of run %s", run.pk)
        _finish_analysis(run, "Could not reach the task queue.")


def _finish_analysis(run: TestRun, error: str = "") -> None:
    run.analysis_status = TestRun.Analysis.FAILED if error else TestRun.Analysis.DONE
    run.analysis_error = error
    run.save(update_fields=["analysis_status", "analysis_error", "summary"])


@shared_task
def analyze_run(run_id: int) -> None:
    run = TestRun.objects.select_related("story").filter(pk=run_id).first()
    if run is None or run.analysis_status != TestRun.Analysis.PENDING:
        return
    try:
        explained = analyze(run)
    except GenerationError as e:
        _finish_analysis(run, str(e))
    except Exception:
        logger.exception("Analysis of run %s crashed", run_id)
        _finish_analysis(run, "The analysis crashed. See the worker's log.")
    else:
        _finish_analysis(run, "" if explained else "Gemini did not explain any of the failures.")


def _execute(run: TestRun) -> None:
    if not target_answers(run.target_url):
        _finish(run, TestRun.Status.FAILED, f"Nothing is answering at {run.target_url}. Start the app under test first.")
        return

    sandbox = run_script(run.script, run.target_url, settings.TEST_RUN_TIMEOUT)
    run.output = sandbox.output

    # Function names start with test_<case id>_, see builder.function_name.
    names = {int(m[2]): m[1] for m in re.finditer(r"^def (test_(\d+)\w*)\b", run.script, re.M)}
    broken = broken_tests(sandbox, names.values())
    if broken:
        _repair(run, sandbox, broken)
    still_broken = broken_tests(sandbox, names.values())

    missing = "Timed out before this test finished." if sandbox.timed_out else "The test never ran. See the output."
    rows = []
    for case in TestCase.objects.filter(pk__in=names):
        name = names[case.pk]
        result = sandbox.results.get(name, {"outcome": TestResult.Outcome.ERROR, "log": missing})
        row = TestResult(run=run, test_case=case, outcome=result["outcome"], log=result["log"])
        row.script_error = name in still_broken
        row.repaired = name in broken and name in sandbox.results and not row.script_error
        rows.append(row)
    TestResult.objects.bulk_create(rows)

    if sandbox.timed_out:
        _finish(run, TestRun.Status.FAILED, f"Stopped after {settings.TEST_RUN_TIMEOUT} seconds.")
    elif not sandbox.results:
        _finish(run, TestRun.Status.FAILED, "The tests could not be started. See the output.")
    else:
        _finish(run, TestRun.Status.FINISHED)


def broken_tests(sandbox: SandboxResult, names) -> set[str]:
    """Tests that could not run because the script itself is wrong. Failed checks never count."""
    if not sandbox.results:
        return set(names) if not sandbox.timed_out and LOAD_ERROR.search(sandbox.output) else set()
    return {name for name, result in sandbox.results.items() if result["script_error"]}


def _repair(run: TestRun, sandbox: SandboxResult, broken: set[str]) -> None:
    """Try one repair, then rerun only the broken tests and merge their results into `sandbox`."""
    run.repair_attempted = True
    logs = [sandbox.results[name]["log"] for name in sorted(broken) if name in sandbox.results]
    try:
        repaired = repair_script(run.script, "\n\n".join(logs) or sandbox.output)
    except GenerationError as e:
        run.repair_note = f"Not repaired. {e}"
        return
    run.repaired_script = repaired.script
    run.repair_note = repaired.explanation
    second = run_script(repaired.script, run.target_url, settings.TEST_RUN_TIMEOUT, only=sorted(broken))
    run.output = f"--- First attempt ---\n{sandbox.output}\n--- After the repair ---\n{second.output}"
    sandbox.results.update(second.results)
    sandbox.output = second.output
    sandbox.timed_out = sandbox.timed_out or second.timed_out
