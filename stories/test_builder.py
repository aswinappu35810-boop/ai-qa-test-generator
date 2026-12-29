import json
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from django.test import TestCase as DjangoTestCase
from django.urls import reverse

from sample_app.app import make_server

from .builder import build_script, build_suite
from .forms import TestCaseForm
from .models import Story, TestCase

EMAIL = "lock@example.com"
PASSWORD = "ValidPass123"


def body(password, email=EMAIL):
    return json.dumps({"email": email, "password": password})


def post(path, payload, status):
    return {"method": "POST", "path": path, "body": payload, "expected_status": status}


def check(payload, status, text=(), keys=()):
    return {**post("/api/login", payload, status), "expected_text": list(text), "expected_keys": list(keys)}


class BuilderTests(DjangoTestCase):
    def setUp(self):
        self.story = Story.objects.create(title="Login", description="d")

    def case(self, title="Valid login", **kwargs):
        kwargs.setdefault("setup", [post("/test/users", body(PASSWORD), 201)])
        kwargs.setdefault("request", check(body(PASSWORD), 200, keys=["token"]))
        return TestCase.objects.create(story=self.story, title=title, expected_result="x", **kwargs)

    def test_model_text_cannot_become_code(self):
        nasty = 'x"\'); import os\nraise SystemExit  #'
        script = build_script(self.case(title=nasty, request=check(nasty, 200, text=[nasty])))
        tree = compile(script, "generated", "exec", flags=0x400, dont_inherit=True)  # AST only
        names = [type(node).__name__ for node in tree.body]
        self.assertEqual(names, ["Import", "Import", "Assign", "FunctionDef", "FunctionDef", "FunctionDef"])
        self.assertIn(repr(nasty), script)

    def test_paths_cannot_leave_the_target(self):
        for path in ("http://evil.test/x", "//evil.test/x", "@evil.test", "/a b"):
            self.assertEqual(build_script(self.case(request={**check("", 200), "path": path})), "", path)

    def test_old_case_has_no_script(self):
        self.assertEqual(build_script(self.case(request={})), "")

    def test_edit_form_rejects_bad_request(self):
        form = TestCaseForm(
            {"title": "t", "type": "positive", "steps": "s", "expected_result": "e",
             "setup": "[]", "request": '{"method": "POST"}'},
            instance=self.case(),
        )
        self.assertFalse(form.is_valid())
        self.assertIn("request", form.errors)

    def test_file_has_only_approved_cases(self):
        url = reverse("story_script", args=[self.story.pk])
        self.case(title="yes", status="approved")
        self.case(title="not yet")
        r = self.client.get(url)
        self.assertContains(r, "_yes():")
        self.assertNotContains(r, "not_yet")

    def test_generated_file_runs_and_finds_a_planted_bug(self):
        cases = [
            self.case(),
            self.case(
                title="Seven character password",
                setup=[],
                request=check(body("abcdefg"), 400),
            ),
        ]
        for buggy, expected in ((False, "2 passed"), (True, "1 failed, 1 passed")):
            self.assertIn(expected, self.run_suite(build_suite(cases), buggy))

    def run_suite(self, code, buggy):
        server = make_server(0, buggy)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as folder:
                Path(folder, "test_generated.py").write_text(code, encoding="utf-8")
                return subprocess.run(
                    [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "test_generated.py"],
                    cwd=folder,
                    env={**os.environ, "BASE_URL": f"http://127.0.0.1:{server.server_port}"},
                    capture_output=True,
                    text=True,
                    timeout=60,
                ).stdout
        finally:
            server.shutdown()
            server.server_close()
