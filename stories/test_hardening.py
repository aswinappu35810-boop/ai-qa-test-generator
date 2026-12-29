import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.test import SimpleTestCase, override_settings
from django.test import TestCase as DjangoTestCase
from pydantic import ValidationError

from . import llm
from .evaluation import evaluate_repair
from .models import Story, TestRun
from .sandbox import SandboxError, _container_url, run_script
from .schemas import ApiRequest, GeneratedSuite
from .tasks import analyze_run, execute_run

CODE = "def test_1():\n    pass\n"


@override_settings(TEST_SANDBOX="docker", TEST_SANDBOX_IMAGE="img")
class DockerSandboxTests(SimpleTestCase):
    """Checks the command and the handling around it. Docker itself is replaced by a stand-in."""

    def run_with(self, fake, **kwargs):
        with patch("stories.sandbox.subprocess.run", side_effect=fake) as run:
            try:
                return run_script(CODE, "http://127.0.0.1:8001", 5, **kwargs), run
            except SandboxError as e:
                return e, run

    @staticmethod
    def folder(command):
        mount = command[command.index("--mount") + 1]
        return Path(mount.removeprefix("type=bind,source=").removesuffix(",target=/work"))

    def test_command_and_results(self):
        def fake(command, stdout, **kwargs):
            folder = self.folder(command)
            self.assertEqual((folder / "test_generated.py").read_text(), CODE)
            (folder / "results.jsonl").write_text(
                '{"name": "test_1", "outcome": "pass", "log": "", "script_error": false}\n'
            )
            stdout.write(b"1 passed")
            return subprocess.CompletedProcess(command, 0)

        with patch.dict(os.environ, {"GEMINI_API_KEY": "secret-key"}):
            result, run = self.run_with(fake, only=["test_1"])
        command = run.call_args.args[0]
        self.assertEqual((result.results["test_1"]["outcome"], result.output), ("pass", "1 passed"))
        self.assertEqual(command[-3:], ["img", "/work", "test_1"])
        self.assertIn("BASE_URL=http://host.docker.internal:8001", command)
        for flag in ("--read-only", "--cap-drop", "--pids-limit", "--memory"):
            self.assertIn(flag, command)
        self.assertNotIn("secret-key", " ".join(command))

    def test_timeout_removes_the_container(self):
        def fake(command, **kwargs):
            if command[1] == "run":
                raise subprocess.TimeoutExpired(command, 5)

        result, run = self.run_with(fake)
        self.assertTrue(result.timed_out)
        started, removed = (call.args[0] for call in run.call_args_list)
        self.assertEqual(removed, ["docker", "rm", "--force", started[started.index("--name") + 1]])

    def test_docker_missing(self):
        error, _ = self.run_with(FileNotFoundError)
        self.assertIn("not installed", str(error))

    def test_docker_not_running_or_image_missing(self):
        def fake(command, stdout, **kwargs):
            stdout.write(b"No such image: img")
            stdout.flush()
            return subprocess.CompletedProcess(command, 125)

        error, _ = self.run_with(fake)
        self.assertIn("No such image", str(error))

    def test_only_local_addresses_are_rewritten(self):
        self.assertEqual(_container_url("http://localhost"), "http://host.docker.internal")
        self.assertEqual(_container_url("https://api.example.com:8443/v1"), "https://api.example.com:8443/v1")


class SandboxFailureTests(DjangoTestCase):
    def test_reason_is_shown_on_the_run(self):
        run = TestRun.objects.create(
            story=Story.objects.create(title="t", description="d"), target_url="http://x", script=CODE
        )
        with patch("stories.tasks.target_answers", return_value=True), \
                patch("stories.tasks.run_script", side_effect=SandboxError("Docker is off")):
            execute_run(run.pk)
        run.refresh_from_db()
        self.assertEqual((run.status, run.error), ("failed", "Docker is off"))

    def test_a_crash_never_leaves_a_run_unfinished(self):
        story = Story.objects.create(title="t", description="d")
        run = TestRun.objects.create(story=story, target_url="http://x", script=CODE)
        with patch("stories.tasks._execute", side_effect=RuntimeError), self.assertLogs("stories.tasks"):
            execute_run(run.pk)
        run.refresh_from_db()
        self.assertEqual(run.status, "failed")
        self.assertIn("crashed", run.error)

        run = TestRun.objects.create(story=story, analysis_status=TestRun.Analysis.PENDING)
        with patch("stories.tasks.analyze", side_effect=RuntimeError), self.assertLogs("stories.tasks"):
            analyze_run(run.pk)
        run.refresh_from_db()
        self.assertEqual(run.analysis_status, TestRun.Analysis.FAILED)
        self.assertIn("crashed", run.analysis_error)


class SettingsTests(SimpleTestCase):
    def load(self, **env):
        # Empty values also stop .env from filling these in.
        blank = dict.fromkeys(("DJANGO_DEBUG", "DJANGO_SECRET_KEY", "DJANGO_ALLOWED_HOSTS", "TEST_SANDBOX"), "")
        return subprocess.run(
            [sys.executable, "-c", "import config.settings as s; print(s.DEBUG, s.ALLOWED_HOSTS)"],
            cwd=settings.BASE_DIR, env={**os.environ, **blank, **env}, capture_output=True, text=True, timeout=60,
        )

    def test_debug_off_needs_a_secret_key(self):
        self.assertIn("DJANGO_SECRET_KEY", self.load(DJANGO_DEBUG="0").stderr)
        result = self.load(DJANGO_DEBUG="0", DJANGO_SECRET_KEY="k", DJANGO_ALLOWED_HOSTS="a.com, b.com")
        self.assertEqual(result.stdout.strip(), "False ['a.com', 'b.com']", result.stderr)

    def test_works_with_nothing_set(self):
        self.assertEqual(self.load().stdout.strip(), "True []")

    def test_misspelled_sandbox_is_refused(self):
        self.assertIn("TEST_SANDBOX must be", self.load(TEST_SANDBOX="dokcer").stderr)

    def test_example_file_holds_no_key(self):
        lines = (settings.BASE_DIR / ".env.example").read_text(encoding="utf-8").splitlines()
        self.assertIn("GEMINI_API_KEY=", lines)


class GeminiLimitTests(SimpleTestCase):
    """Uses the real library against a local server, because the library's own retries are the risk."""

    def ask(self, status):
        calls = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                calls.append(self.path)
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.send_response(status)
                self.send_header("Retry-After", "30")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        options = {**llm.HTTP_OPTIONS, "base_url": f"http://127.0.0.1:{server.server_port}"}
        started = time.monotonic()
        try:
            with override_settings(GEMINI_API_KEY="k"), patch("stories.llm.HTTP_OPTIONS", options), \
                    patch("stories.llm.BUSY_WAIT", 0), self.assertLogs("stories.llm"), \
                    self.assertRaises(llm.GeminiUnavailable) as caught:
                llm.ask("s", "p", GeneratedSuite)
        finally:
            server.shutdown()
            server.server_close()
        self.assertLess(time.monotonic() - started, 15)
        return str(caught.exception), len(calls)

    def test_limit_is_reported_at_once(self):
        message, calls = self.ask(429)
        self.assertIn("limit reached", message)
        self.assertEqual(calls, 1)

    def test_busy_is_retried_once(self):
        message, calls = self.ask(503)
        self.assertIn("busy", message)
        self.assertEqual(calls, 2)

    def test_limit_is_not_scored_as_a_failed_repair(self):
        with patch("stories.evaluation.run_with_repair", side_effect=llm.GeminiUnavailable("limit")):
            self.assertEqual(evaluate_repair("import requests\n", ["test_1"]), [])


class PathTests(SimpleTestCase):
    def path(self, value):
        return ApiRequest(method="GET", path=value, body="").path

    def test_harmless_slips_are_cleaned_up(self):
        for value in (" /api/login", "/api/login\n", "\\/api\\/login"):
            self.assertEqual(self.path(value), "/api/login")

    def test_paths_that_could_leave_the_target_are_still_refused(self):
        for value in ("//evil.com", " //evil.com", "\\/\\/evil.com", "/\\evil.com", "\\\\evil.com",
                      "http://evil.com", "@evil.com", "/a b", ""):
            with self.assertRaises(ValidationError, msg=value):
                self.path(value)
