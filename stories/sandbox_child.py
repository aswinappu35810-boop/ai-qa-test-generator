"""Runs one generated pytest file with network and file access restricted.

Started by sandbox.py as a separate process. It must not import Django or
anything else from this project.

The limits are Python audit hooks. They stop generated code from reaching other
servers, reading the project's files or starting programs, but they are not a
security boundary against deliberately hostile code. A container is.
"""

import importlib
import json
import os
import socket
import sys
from urllib.parse import urlsplit

# Loaded before the limits apply, because importing them needs more access.
import colorama  # noqa: F401
import encodings.idna  # noqa: F401
import pytest
import requests  # noqa: F401

FOLDER = os.path.realpath(sys.argv[1])
FILE = os.path.join(FOLDER, "test_generated.py")
TARGET = urlsplit(os.environ["BASE_URL"])
PORT = TARGET.port or (443 if TARGET.scheme == "https" else 80)
ADDRESSES = {info[4][0] for info in socket.getaddrinfo(TARGET.hostname, PORT, type=socket.SOCK_STREAM)}

WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
READABLE = [FOLDER, os.path.realpath(__file__)] + [
    os.path.realpath(p) for p in {sys.prefix, sys.base_prefix}
]
SCRIPT_ERRORS = (SyntaxError, ImportError, NameError)  # what the repair step may fix
FORBIDDEN = ("subprocess.", "os.system", "os.exec", "os.spawn", "os.posix_spawn", "os.startfile", "os.fork",
             "_winapi.CreateProcess", "ctypes.dlopen", "sqlite3.connect", "winreg.SetValue", "winreg.CreateKey",
             "winreg.DeleteKey", "winreg.DeleteValue", "socket.bind", "socket.sendto", "socket.sendmsg")
CHANGES = ("os.remove", "os.rename", "os.link", "os.symlink", "os.rmdir", "os.mkdir", "os.truncate", "os.chmod")


def inside(path, roots):
    path = os.path.normcase(os.path.realpath(os.fsdecode(path)))
    return any(path == r or path.startswith(r + os.sep) for r in map(os.path.normcase, roots))


def refuse(what):
    raise PermissionError(f"Blocked by the test sandbox: {what}")


def guard(event, args):
    if event == "open":
        path, mode, flags = args
        if isinstance(path, int) or os.fsdecode(path).lower() in (os.devnull, "\\\\.\\nul"):
            return
        writing = bool((flags or 0) & WRITE_FLAGS) or (isinstance(mode, str) and any(c in mode for c in "wax+"))
        if not inside(path, [FOLDER] if writing else READABLE):
            refuse(f"{'writing' if writing else 'reading'} {os.fsdecode(path)}")
    elif event in CHANGES:
        for path in args[:2]:
            if isinstance(path, (str, bytes, os.PathLike)) and not inside(path, [FOLDER]):
                refuse(f"{event} {os.fsdecode(path)}")
    elif event == "socket.connect":
        address = args[1]
        if not isinstance(address, tuple) or address[0] not in ADDRESSES or address[1] != PORT:
            refuse(f"connecting to {address}")
    elif event == "socket.getaddrinfo":
        if args[0] not in ADDRESSES | {TARGET.hostname}:
            refuse(f"looking up {args[0]}")
    elif event.startswith(FORBIDDEN):
        refuse(event)


class Recorder:
    """Writes each result as it happens, so a timeout keeps the finished ones."""

    def __init__(self):
        self.file = open(os.path.join(FOLDER, "results.jsonl"), "a", encoding="utf-8")

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_makereport(self, item, call):
        report = yield
        if report.when == "call" or report.failed:
            if report.passed:
                outcome = "pass"
            else:
                outcome = "fail" if call.excinfo and call.excinfo.errisinstance(AssertionError) else "error"
            row = {
                "name": item.name,
                "outcome": outcome,
                "log": report.longreprtext,
                "script_error": bool(call.excinfo and call.excinfo.errisinstance(SCRIPT_ERRORS)),
            }
            self.file.write(json.dumps(row) + "\n")
            self.file.flush()
        return report


if __name__ == "__main__":
    recorder = Recorder()
    importlib.invalidate_caches()
    sys.addaudithook(guard)
    sys.exit(pytest.main(
        ["-q", "--tb=short", "--color=no", "-p", "no:cacheprovider", "--rootdir", FOLDER,
         *(f"{FILE}::{name}" for name in sys.argv[2:])] + ([] if sys.argv[2:] else [FILE]),
        plugins=[recorder],
    ))
