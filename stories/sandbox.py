"""Runs generated pytest code away from Django, in a restricted process or a Docker container.

settings.TEST_SANDBOX picks which. Both run sandbox_child.py and leave the same files behind.
"""

import json
import os
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from django.conf import settings

CHILD = Path(__file__).with_name("sandbox_child.py")
MAX_LOG = 20_000
HOST = "host.docker.internal"  # what a container calls the machine it runs on
DOCKER_FAILED = (125, 126, 127)  # `docker run` itself failed; the tests never started


class SandboxError(Exception):
    """The sandbox could not start. The message is safe to show to the user."""


@dataclass
class SandboxResult:
    results: dict[str, dict]  # test function name -> {"outcome", "log", "script_error"}
    output: str
    timed_out: bool


def _clip(text: str) -> str:
    return text if len(text) <= MAX_LOG else text[:MAX_LOG] + "\n... (cut)"


def _environment(folder: str, target_url: str) -> dict:
    # Built from scratch: the API key and other secrets must not reach the tests.
    env = {
        "BASE_URL": target_url,
        "NO_PROXY": "*",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        "TEMP": folder,
        "TMP": folder,
        "TMPDIR": folder,
    }
    for name in ("SYSTEMROOT", "PATH"):
        if name in os.environ:
            env[name] = os.environ[name]
    return env


def _run_process(folder: str, target_url: str, timeout: float, only: list[str], output) -> None:
    # -I ignores PYTHON* variables and user packages; -B writes no .pyc files.
    subprocess.run(
        [sys.executable, "-I", "-B", "-X", "utf8", str(CHILD), folder, *only],
        cwd=folder,
        env=_environment(folder, target_url),
        stdin=subprocess.DEVNULL,
        stdout=output,
        stderr=subprocess.STDOUT,
        timeout=timeout,
    )


def _container_url(url: str) -> str:
    """Inside a container, 127.0.0.1 is the container itself, so point at the host instead."""
    parts = urlsplit(url)
    if parts.hostname not in ("127.0.0.1", "localhost", "::1"):
        return url
    return parts._replace(netloc=f"{HOST}:{parts.port}" if parts.port else HOST).geturl()


def _docker_command(name: str, folder: str, target_url: str, only: list[str]) -> list[str]:
    command = [
        "docker", "run", "--rm", "--name", name, "--pull", "never",
        "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--memory", "512m", "--pids-limit", "128", "--cpus", "1",
        "--add-host", f"{HOST}:host-gateway",
        "--mount", f"type=bind,source={folder},target=/work", "--workdir", "/work",
        "--env", f"BASE_URL={_container_url(target_url)}",
        "--env", "NO_PROXY=*",
        "--env", "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1",
        "--env", "TMPDIR=/work",
    ]
    if hasattr(os, "getuid"):  # on Linux and macOS, only this user may write to the folder
        command += ["--user", f"{os.getuid()}:{os.getgid()}"]
    return [*command, settings.TEST_SANDBOX_IMAGE, "/work", *only]


def _run_docker(folder: str, target_url: str, timeout: float, only: list[str], output) -> None:
    name = f"qa-run-{uuid.uuid4().hex}"
    try:
        done = subprocess.run(
            _docker_command(name, folder, target_url, only),
            stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT, timeout=timeout,
        )
    except FileNotFoundError:
        raise SandboxError("TEST_SANDBOX is set to docker, but Docker is not installed on this computer.")
    except BaseException:
        # Stopping the docker command does not stop the container it started.
        subprocess.run(["docker", "rm", "--force", name], capture_output=True, timeout=30)
        raise
    if done.returncode in DOCKER_FAILED:
        output.seek(0)
        reason = output.read().decode("utf-8", "replace").strip()[-500:]
        raise SandboxError(
            "Docker could not start the sandbox. Check that Docker is running and that the image "
            f"has been built (see the README). Docker said: {reason}"
        )


def run_script(code: str, target_url: str, timeout: float, only: Iterable[str] = ()) -> SandboxResult:
    """Run every test in `code`, or just the test functions named in `only`."""
    run = _run_docker if settings.TEST_SANDBOX == "docker" else _run_process
    # ignore_cleanup_errors: Windows can hold a file briefly after a process is killed.
    with tempfile.TemporaryDirectory(prefix="qa-run-", ignore_cleanup_errors=True) as folder:
        Path(folder, "test_generated.py").write_text(code, encoding="utf-8")
        timed_out = False
        with open(Path(folder, "output.txt"), "w+b") as output:
            try:
                run(folder, target_url, timeout, list(only), output)
            except subprocess.TimeoutExpired:
                timed_out = True
            output.seek(0)
            text = output.read().decode("utf-8", "replace")

        results = {}
        rows = Path(folder, "results.jsonl")
        if rows.is_file() and not rows.is_symlink():  # a link could point at any file on this machine
            for line in rows.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    row = json.loads(line)
                except ValueError:
                    continue  # the process was killed halfway through a line
                results[row["name"]] = {
                    "outcome": row["outcome"],
                    "log": _clip(row["log"]),
                    "script_error": row["script_error"],
                }
        return SandboxResult(results, _clip(text), timed_out)
