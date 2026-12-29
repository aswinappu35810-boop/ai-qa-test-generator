"""A tiny login API to run the generated tests against.

    python sample_app/app.py                        # with three planted bugs (default)
    python sample_app/app.py --fixed                # behaves as the requirement says
    python sample_app/app.py --bugs lock_after_6    # only the bugs you name
    python sample_app/app.py --list                 # show every bug

Every bug breaks something the login story states. `manage.py evaluate` turns
them on one at a time to measure how many the generated tests catch.

Data lives in memory and is lost on restart.
"""

import argparse
import json
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BUGS = {
    "accepts_7_characters": "A 7-character password is accepted",
    "rejects_8_characters": "An 8-character password is rejected",
    "accepts_65_characters": "A 65-character password is accepted",
    "rejects_64_characters": "A 64-character password is rejected",
    "no_token": "A successful login returns no token",
    "wrong_password_message": "A wrong password answers with a different message",
    "wrong_password_403": "A wrong password returns 403 instead of 401",
    "unregistered_message": "An unregistered email answers \"User not found\"",
    "unregistered_404": "An unregistered email returns 404 instead of 401",
    "missing_email_401": "A missing email returns 401 instead of 400",
    "missing_password_401": "A missing password returns 401 instead of 400",
    "email_format_ignored": "An email without \"@\" is not rejected",
    "lock_after_4": "The account locks after 4 failed attempts",
    "lock_after_6": "The account locks after 6 failed attempts",
    "locked_403": "A locked account returns 403 instead of 423",
    "lock_skipped_for_valid_password": "A locked account still accepts the correct password",
    "password_ignores_case": "The password check ignores upper and lower case",
    "password_first_8_only": "Only the first 8 characters of the password are checked",
}
DEFAULT_BUGS = ("accepts_7_characters", "lock_after_6", "unregistered_message")


class LoginApp:
    def __init__(self, bugs=()):
        unknown = set(bugs) - set(BUGS)
        if unknown:
            raise ValueError(f"Unknown bugs: {', '.join(sorted(unknown))}")
        self.bugs = frozenset(bugs)
        self.users: dict[str, str] = {}
        self.failures: dict[str, int] = {}

    def create_user(self, data):
        email, password = data.get("email"), data.get("password")
        if not isinstance(email, str) or not isinstance(password, str):
            return 400, {"message": "Email and password are required"}
        self.users[email] = password
        self.failures.pop(email, None)
        return 201, {"message": "User created"}

    def _matches(self, stored: str, given: str) -> bool:
        if "password_ignores_case" in self.bugs:
            return stored.lower() == given.lower()
        if "password_first_8_only" in self.bugs:
            return stored[:8] == given[:8]
        return stored == given

    def login(self, data):
        bugs = self.bugs
        email, password = data.get("email"), data.get("password")
        if not isinstance(email, str) or not email:
            return 401 if "missing_email_401" in bugs else 400, {"message": "Email and password are required"}
        if not isinstance(password, str) or not password:
            return 401 if "missing_password_401" in bugs else 400, {"message": "Email and password are required"}
        if "@" not in email and "email_format_ignored" not in bugs:
            return 400, {"message": "Invalid email"}
        shortest = 7 if "accepts_7_characters" in bugs else 9 if "rejects_8_characters" in bugs else 8
        longest = 65 if "accepts_65_characters" in bugs else 63 if "rejects_64_characters" in bugs else 64
        if not shortest <= len(password) <= longest:
            return 400, {"message": "Password must be 8 to 64 characters"}

        if email not in self.users:
            status = 404 if "unregistered_404" in bugs else 401
            return status, {"message": "User not found" if "unregistered_message" in bugs else "Invalid credentials"}

        correct = self._matches(self.users[email], password)
        limit = 4 if "lock_after_4" in bugs else 6 if "lock_after_6" in bugs else 5
        locked = self.failures.get(email, 0) >= limit
        if locked and not (correct and "lock_skipped_for_valid_password" in bugs):
            return 403 if "locked_403" in bugs else 423, {"message": "Account locked"}
        if not correct:
            self.failures[email] = self.failures.get(email, 0) + 1
            status = 403 if "wrong_password_403" in bugs else 401
            message = "Wrong password" if "wrong_password_message" in bugs else "Invalid credentials"
            return status, {"message": message}

        self.failures.pop(email, None)
        return 200, {"message": "Welcome"} if "no_token" in bugs else {"token": secrets.token_hex(16)}


def make_server(port: int, buggy: bool = True, bugs=None) -> ThreadingHTTPServer:
    """`bugs` names the bugs to plant. Without it, `buggy` picks the default three or none."""
    app = LoginApp(bugs if bugs is not None else DEFAULT_BUGS if buggy else ())
    routes = {"/api/login": app.login, "/test/users": app.create_user}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            route = routes.get(self.path)
            if route is None:
                return self.reply(404, {"message": "Not found"})
            try:
                data = json.loads(raw or b"{}")
            except ValueError:
                return self.reply(400, {"message": "Invalid JSON"})
            if not isinstance(data, dict):
                return self.reply(400, {"message": "Invalid JSON"})
            self.reply(*route(data))

        def reply(self, status, payload):
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8001)
    parser.add_argument("--fixed", action="store_true", help="turn the planted bugs off")
    parser.add_argument("--bugs", help="comma-separated names of the bugs to plant")
    parser.add_argument("--list", action="store_true", help="show every bug and exit")
    args = parser.parse_args()
    if args.list:
        for name, text in BUGS.items():
            print(f"{name:34}{text}")
        raise SystemExit
    bugs = args.bugs.split(",") if args.bugs else () if args.fixed else DEFAULT_BUGS
    try:
        server = make_server(args.port, bugs=bugs)
    except ValueError as e:
        parser.error(str(e))
    print(f"Sample login API on http://127.0.0.1:{args.port} (bugs: {', '.join(bugs) or 'none'})")
    server.serve_forever()
