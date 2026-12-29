"""Measures how good the generated tests are, using the sample login API.

A suite first runs against the correct API: a test that does not pass there is a
false alarm. It then runs once per planted bug. A bug counts as caught when a
test that passed on the correct API no longer passes.
"""

import threading
import time
from contextlib import contextmanager

from django.conf import settings

from sample_app.app import BUGS, make_server

from .builder import build_suite, can_build, function_name
from .generator import generate_test_cases
from .llm import GeminiUnavailable, GenerationError
from .models import Evaluation, Story
from .repair import repair_script
from .sandbox import run_script
from .stats import percent
from .tasks import broken_tests

BENCHMARK = {
    "title": "User login",
    "description": (
        "As a registered user, I want to log in with my email and password so that I can access my account.\n\n"
        'The login API is POST /api/login with a JSON body containing "email" and "password".'
    ),
    "acceptance_criteria": "\n".join([
        "A valid email and password returns status 200 and an auth token",
        'A wrong password returns status 401 with the message "Invalid credentials"',
        'An unregistered email returns status 401 with the message "Invalid credentials"',
        "A missing email or password returns status 400",
        'An email without "@" returns status 400',
        "The password must be 8 to 64 characters, otherwise status 400 is returned",
        "After 5 failed attempts the account is locked and status 423 is returned",
    ]),
    "test_environment": (
        'POST /test/users with a JSON body {"email": ..., "password": ...} creates an account and returns 201. '
        "Use it in setup.\n"
        'A successful login response has the key "token". Error responses have the key "message".'
    ),
}

# Ways to break a working script: what is replaced, and with what. The first match is replaced.
FAULTS = {
    "Missing import": ("import requests\n", ""),
    "Misspelled module": ("import requests\n", "import request\n"),
    "Stray bracket": (", response.text\n", "), response.text\n"),
    "Missing colon": ("():\n    # ", "()\n    # "),
    "Unclosed text": ("send('POST'", "send('POST"),
    "Misspelled variable": ("assert response.", "assert resposne."),
}


@contextmanager
def sample_api(*bugs):
    server = make_server(0, bugs=bugs)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


def run(script: str, *bugs, only=()):
    with sample_api(*bugs) as url:
        return run_script(script, url, settings.TEST_RUN_TIMEOUT, only=only)


def run_with_repair(script: str, names: list[str]) -> dict:
    """Run against the correct API, with the same single repair attempt a normal run gets."""
    first = run(script)
    broken = broken_tests(first, names)
    results, still_broken, note = dict(first.results), broken, ""
    if broken:
        logs = "\n\n".join(first.results[n]["log"] for n in sorted(broken) if n in first.results)
        try:
            repaired = repair_script(script, logs or first.output)
        except GeminiUnavailable:
            raise  # a used-up quota must not be scored as a failed repair
        except GenerationError as e:
            note = f"Not repaired. {e}"
        else:
            script, note = repaired.script, repaired.explanation
            second = run(script, only=sorted(broken))
            results.update(second.results)
            still_broken = broken_tests(second, broken)
    return {
        "script": script,
        "results": results,
        "before": len(names) - len(broken),
        "after": len(names) - len(still_broken),
        "note": note,
    }


def evaluate_suite(cases, log=lambda text: None) -> dict:
    cases = [c for c in cases if can_build(c)]
    if not cases:
        raise ValueError("None of these test cases has a script.")
    titles = {function_name(c): c.title for c in cases}
    started = time.monotonic()
    baseline = run_with_repair(build_suite(cases), list(titles))
    seconds = time.monotonic() - started

    def result(name):
        return baseline["results"].get(name, {"outcome": "error", "log": "The test never ran."})

    trusted = [n for n in titles if result(n)["outcome"] == "pass"]
    log(f"{len(trusted)} of {len(titles)} tests pass on the correct API")
    caught = {}
    for bug in BUGS:
        results = run(baseline["script"], bug).results
        caught[bug] = [titles[n] for n in trusted if n in results and results[n]["outcome"] != "pass"]
        log(f"{'caught' if caught[bug] else 'MISSED':7} {bug}")
    return {
        "tests": len(titles),
        "run_seconds": round(seconds, 1),
        "runnable_before": baseline["before"],
        "runnable_after": baseline["after"],
        "false_alarms": [
            {"title": titles[n], "outcome": result(n)["outcome"], "log": result(n)["log"][-1500:]}
            for n in titles
            if n not in trusted
        ],
        "caught": caught,
        "script": baseline["script"],
    }


def evaluate_repair(script: str, names: list[str], log=lambda text: None) -> list[dict]:
    """Break a working script on purpose, one fault at a time, and see whether the repair fixes it."""
    rows = []
    for fault, (old, new) in FAULTS.items():
        if old not in script:
            continue
        try:
            result = run_with_repair(script.replace(old, new, 1), names)
        except GeminiUnavailable as e:
            log(f"{fault}: skipped. {e}")
            continue
        rows.append({
            "fault": fault,
            "tests": len(names),
            "before": result["before"],
            "after": result["after"],
            "note": result["note"],
        })
        log(f"{fault}: {result['before']} -> {result['after']} of {len(names)} runnable. {result['note']}")
    return rows


def generate_with_retries(story: Story, log, attempts=4, wait=60) -> list:
    for attempt in range(1, attempts + 1):
        try:
            return generate_test_cases(story)
        except GenerationError as e:
            if attempt == attempts or not settings.GEMINI_API_KEY:
                raise
            log(f"{e} Waiting {wait} seconds.")
            time.sleep(wait)


def evaluate_generated(suites: int, with_repair: bool, log=lambda text: None) -> Evaluation:
    """Generate fresh suites for the benchmark story and score them without human review."""
    report = {"suites": [], "repair": [], "reviewed": False}
    for number in range(1, suites + 1):
        log(f"Suite {number} of {suites}: generating")
        story = Story.objects.create(**BENCHMARK)
        try:
            started = time.monotonic()
            cases = generate_with_retries(story, log)
            seconds = round(time.monotonic() - started)
            suite = {**evaluate_suite(cases, log), "generate_seconds": seconds}
            report["suites"].append(suite)
            if with_repair and number == suites:
                names = [function_name(c) for c in cases if can_build(c)]
                report["repair"] = evaluate_repair(suite["script"], names, log)
        finally:
            story.delete()
    name = f"{suites} generated suite{'s' if suites > 1 else ''}"
    return Evaluation.objects.create(name=name, model=settings.GEMINI_MODEL, report=report)


def evaluate_story(story: Story, with_repair: bool, log=lambda text: None) -> Evaluation:
    """Score a story's approved test cases as they are."""
    cases = list(story.test_cases.filter(status="approved").order_by("pk"))
    suite = evaluate_suite(cases, log)
    names = [function_name(c) for c in cases if can_build(c)]
    repair = evaluate_repair(suite["script"], names, log) if with_repair else []
    return Evaluation.objects.create(
        name=f"Approved tests of {story.title}"[:200],
        model=settings.GEMINI_MODEL,
        report={"suites": [suite], "repair": repair, "reviewed": True},
    )


def summarize(evaluation: Evaluation) -> dict:
    suites, repair = evaluation.report["suites"], evaluation.report["repair"]
    tests = sum(s["tests"] for s in suites)
    bugs = [
        {
            "name": key,
            "text": BUGS.get(key, key),
            "caught": sum(bool(s["caught"][key]) for s in suites),
            "tests": sorted({title for s in suites for title in s["caught"][key]}),
        }
        for key in suites[0]["caught"]
    ]
    caught, chances = sum(b["caught"] for b in bugs), len(bugs) * len(suites)
    alarms = [a for s in suites for a in s["false_alarms"]]
    broken_tests_total = sum(r["tests"] for r in repair)
    return {
        "suites": len(suites),
        "tests": tests,
        "caught": caught,
        "chances": chances,
        "caught_rate": percent(caught, chances),
        "per_suite": [
            {
                "tests": s["tests"],
                "caught": sum(map(bool, s["caught"].values())),
                "bugs": len(s["caught"]),
                "false_alarms": len(s["false_alarms"]),
                "generate_seconds": s.get("generate_seconds"),
                "run_seconds": s["run_seconds"],
            }
            for s in suites
        ],
        "false_alarms": alarms,
        "false_alarm_rate": percent(len(alarms), tests),
        "runnable_before": percent(sum(s["runnable_before"] for s in suites), tests),
        "runnable_after": percent(sum(s["runnable_after"] for s in suites), tests),
        "bugs": sorted(bugs, key=lambda b: b["caught"]),
        "repair": repair,
        "repair_fixed": sum(r["after"] == r["tests"] for r in repair),
        "repair_before": percent(sum(r["before"] for r in repair), broken_tests_total),
        "repair_after": percent(sum(r["after"] for r in repair), broken_tests_total),
    }
