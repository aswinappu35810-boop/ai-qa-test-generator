import json
import os
import threading
import time
from contextlib import contextmanager
from datetime import timedelta
from unittest.mock import patch

from django.conf import settings
from django.test import SimpleTestCase, override_settings
from django.test import TestCase as DjangoTestCase
from django.urls import reverse
from django.utils import timezone

from sample_app.app import make_server

from .models import Story, TestCase, TestRun
from .sandbox import run_script
from .tasks import execute_run


@contextmanager
def sample_app(buggy=True):
    server = make_server(0, buggy)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


class SandboxTests(SimpleTestCase):
    def run_body(self, body, timeout=60):
        """Runs `body` as a test. Being blocked shows up as an error with our message."""
        code = "def test_1():\n" + "".join(f"    {line}\n" for line in body.splitlines())
        with sample_app() as url:
            return run_script(code, url, timeout)

    def assertBlocked(self, body):
        result = self.run_body(body)
        self.assertIn("test_1", result.results, result.output)
        self.assertEqual(result.results["test_1"]["outcome"], "error", body)
        self.assertIn("Blocked by the test sandbox", result.results["test_1"]["log"])

    def test_other_servers_are_blocked(self):
        with sample_app() as other:  # same machine, different port
            self.assertBlocked(f"import socket; socket.create_connection(('127.0.0.1', {other.rsplit(':')[-1]}), 3)")
        self.assertBlocked("import socket; socket.getaddrinfo('example.com', 80)")

    def test_project_files_are_blocked(self):
        target = settings.BASE_DIR / "manage.py"
        self.assertBlocked(f"open({str(target)!r}).read()")
        new = settings.BASE_DIR / "sandbox-escape.txt"
        self.assertBlocked(f"open({str(new)!r}, 'w')")
        self.assertFalse(new.exists())
        self.assertBlocked(f"import os; os.remove({str(new)!r})")

    def test_programs_are_blocked(self):
        self.assertBlocked("import subprocess; subprocess.run(['whoami'])")
        self.assertBlocked("import os; os.system('whoami')")

    def test_secrets_are_not_passed_on(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "secret"}):
            result = self.run_body("import os\nassert 'GEMINI_API_KEY' not in os.environ")
        self.assertEqual(result.results["test_1"]["outcome"], "pass", result.output)

    def test_timeout_stops_the_process_and_keeps_finished_results(self):
        code = "def test_1():\n    pass\n\ndef test_2():\n    import time\n    time.sleep(60)\n"
        start = time.monotonic()
        with sample_app() as url:
            result = run_script(code, url, 6)
        self.assertLess(time.monotonic() - start, 20)
        self.assertTrue(result.timed_out)
        self.assertEqual(list(result.results), ["test_1"])


class RunTests(DjangoTestCase):
    def setUp(self):
        self.story = Story.objects.create(title="Login", description="d")

    def case(self, title, password, expected, status="approved", path="/api/login"):
        body = json.dumps({"email": "a@example.com", "password": password})
        create = {"method": "POST", "path": "/test/users", "body": body, "expected_status": 201}
        return TestCase.objects.create(
            story=self.story, title=title, expected_result="x", status=status, setup=[create],
            request={"method": "POST", "path": path, "body": body, "expected_status": expected,
                     "expected_text": [], "expected_keys": []},
        )

    def start(self, url):
        with override_settings(TEST_TARGET_URL=url), patch("stories.views.execute_run.delay") as delay:
            response = self.client.post(reverse("story_run", args=[self.story.pk]))
        return response, delay

    def test_runs_only_approved_cases_and_saves_results(self):
        self.case("ok", "ValidPass123", 200)
        self.case("short", "abcdefg", 400)  # a planted bug
        self.case("pending", "ValidPass123", 200, status="pending")
        with sample_app() as url:
            _, delay = self.start(url)
            execute_run(*delay.call_args.args)
        run = self.story.runs.get()
        self.assertEqual(run.status, "finished", run.error + run.output)
        self.assertEqual(dict(run.results.values_list("test_case__title", "outcome")), {"ok": "pass", "short": "fail"})
        page = self.client.get(reverse("run_detail", args=[run.pk]))
        self.assertContains(page, "1 passed, 1 failed, 0 errors")
        self.assertContains(self.client.get(reverse("story_detail", args=[self.story.pk])), "1 passed, 1 failed")

    def test_broken_setup_is_an_error_not_a_failure(self):
        case = self.case("bad setup", "ValidPass123", 200)
        case.setup[0]["path"] = "/nope"
        case.save()
        with sample_app() as url:
            _, delay = self.start(url)
            execute_run(*delay.call_args.args)
        self.assertEqual(self.story.runs.get().results.get().outcome, "error")

    def test_target_down(self):
        self.case("ok", "ValidPass123", 200)
        _, delay = self.start("http://127.0.0.1:9")
        execute_run(*delay.call_args.args)
        run = self.story.runs.get()
        self.assertEqual((run.status, run.results.count()), ("failed", 0))
        self.assertIn("Nothing is answering", run.error)

    def test_script_that_does_not_parse(self):
        case = self.case("ok", "ValidPass123", 200)
        with sample_app() as url:
            run = TestRun.objects.create(story=self.story, target_url=url, script=f"def test_{case.pk}_x():\n    (")
            execute_run(run.pk)
        run.refresh_from_db()
        self.assertEqual((run.status, run.results.get().outcome), ("failed", "error"))
        self.assertIn("SyntaxError", run.output)

    def test_message_delivered_twice_runs_once(self):
        run = TestRun.objects.create(story=self.story, status="finished")
        with patch("stories.tasks.run_script") as sandbox:
            execute_run(run.pk)
        sandbox.assert_not_called()

    def test_one_run_at_a_time(self):
        self.case("ok", "ValidPass123", 200)
        self.start("http://x")
        _, delay = self.start("http://x")
        delay.assert_not_called()
        self.assertEqual(self.story.runs.count(), 1)

    def test_abandoned_run_does_not_block_a_new_one(self):
        self.case("ok", "ValidPass123", 200)
        old = TestRun.objects.create(story=self.story, status="running")
        TestRun.objects.filter(pk=old.pk).update(started_at=timezone.now() - timedelta(hours=1))
        _, delay = self.start("http://x")
        delay.assert_called_once()
        old.refresh_from_db()
        self.assertEqual(old.status, "failed")

    def test_nothing_approved(self):
        self.case("pending", "ValidPass123", 200, status="pending")
        _, delay = self.start("http://x")
        delay.assert_not_called()

    def test_queue_down(self):
        self.case("ok", "ValidPass123", 200)
        with patch("stories.views.execute_run.delay", side_effect=ConnectionError), self.assertLogs("stories.views"):
            self.client.post(reverse("story_run", args=[self.story.pk]))
        self.assertIn("task queue", self.story.runs.get().error)
