# AI Test-Case and QA Automation Generator

Turns a user story into test cases, then into pytest scripts, runs them against an API and explains what failed.

1. You write a story with its acceptance criteria.
2. Gemini proposes structured test cases.
3. You edit, approve or reject each one. Only approved tests can run.
4. A template turns the approved cases into a pytest file. Gemini fills in data such as paths, bodies and expected statuses. It does not write this code.
5. A Celery worker runs the file in a sandbox. If the script itself is broken, Gemini gets one attempt to repair it. The repair may not change what a test checks.
6. Each failure gets a likely cause and a next step. The dashboard shows pass rates over time.

The website has a home page that explains the steps, a story form with ready-made examples, one-click suggestions and a "Write it for me" button, and a dashboard that says how things stand and what to do next. The moving background can be switched off at the bottom of every page. The palette button at the top switches between four themes (Violet, Ocean, Midnight and Gold), each with its own colours and background. To change a colour, edit that theme's block at the top of `static/app.css`.

Built with Django, Celery, Pydantic, Jinja2, pytest and the Gemini API. It tests HTTP APIs that use JSON, not web pages.

## Setup

You need Python 3.12 or newer (developed on 3.13, Windows 11) and a Gemini API key from [Google AI Studio](https://aistudio.google.com/apikey).

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
python manage.py migrate
```

On Linux or macOS, use `source .venv/bin/activate` and `cp`. Put your key in `.env`, never in `.env.example`.

## Running it

Open three terminals, with the virtual environment active in each:

```powershell
python sample_app/app.py               # the API under test, on port 8001
celery -A config worker -l info        # runs the tests
python manage.py runserver             # the website, on port 8000
```

Open http://127.0.0.1:8000. Restart the worker after changing code or `.env`, because it does not reload by itself.

The sample API is a small login service with three bugs planted in it, so some tests should fail. `--fixed` removes the bugs, `--list` shows all 18 that can be planted, and `--bugs name1,name2` picks some.

### A story to try

Select **New story**, then the **Login** example. It fills in the form with a longer version of this:

- **Title:** User login
- **Description:** As a registered user, I want to log in with my email and password so that I can access my account. The login API is POST /api/login with a JSON body containing "email" and "password".
- **Acceptance criteria:**
  - A valid email and password returns status 200 and an auth token
  - A wrong password returns status 401 with the message "Invalid credentials"
  - The password must be 8 to 64 characters, otherwise status 400 is returned
  - After 5 failed attempts the account is locked and status 423 is returned
- **Test environment:** POST /test/users with a JSON body {"email": ..., "password": ...} creates an account and returns 201. Use it in setup. A successful login response has the key "token". Error responses have the key "message".

The test environment text matters. Without it, Gemini cannot know how to create the accounts its tests need.

## Settings

All of these go in `.env`. Only the key is required.

| Name | Default | Meaning |
|---|---|---|
| `GEMINI_API_KEY` | | Your key |
| `GEMINI_MODEL` | `gemini-helium` | Which model to use |
| `TEST_TARGET_URL` | `http://127.0.0.1:8001` | The only server the tests may talk to |
| `TEST_RUN_TIMEOUT` | `120` | Seconds allowed for one run |
| `TEST_SANDBOX` | `process` | `process` or `docker` |
| `TEST_SANDBOX_IMAGE` | `ai-qa-sandbox` | Docker image for the sandbox |
| `CELERY_BROKER_URL` | a folder of files | For Redis: `redis://127.0.0.1:6379/0` |
| `DJANGO_DEBUG` | `1` | Set to `0` anywhere but your own computer |
| `DJANGO_SECRET_KEY` | | Required when debug is off |
| `DJANGO_ALLOWED_HOSTS` | | Comma-separated host names, required when debug is off |

## The sandbox

Generated tests never run inside Django. They get a temporary folder, a time limit, and an environment without the API key.

**`process` (default)** runs them in a separate Python process. Python audit hooks block other servers, files outside the folder, and starting programs. This stops mistakes. It would not stop code written to escape.

**`docker`** runs the same thing in a container with a read-only file system, no extra privileges, and memory, CPU and process limits. Build the image once, and again if `stories/sandbox_child.py` changes:

```powershell
docker build -t ai-qa-sandbox -f Dockerfile.sandbox stories
```

Then set `TEST_SANDBOX=docker` in `.env` and restart the worker. If Docker is not available, the run fails with the reason; it does not fall back to the weaker sandbox.

- **Docker mode has not been run for real.** It was written on a computer without Docker, and its tests use a stand-in for the `docker` command.
- The limit to one server still comes from the audit hooks, because the container itself has network access.
- On Linux, a container cannot reach an API that listens only on 127.0.0.1, as the sample API does.

## How good are the tests?

`python manage.py evaluate --suites 3 --repair` measures it and saves a report under Evaluation on the website. It generates suites for the login story, runs them against a correct API, then against the same API with one bug at a time.

Result on 19 December 2026 with `gemini-helium`:

| Measure | Result |
|---|---|
| Planted bugs caught | 48 of 54 (16 of 18 in each suite) |
| Tests that failed on the correct API | 0 of 48 |
| Scripts broken on purpose, then repaired | 6 of 6 |

None of the 48 generated tests needed a repair, so a script was broken in six ways to test that step.

Read these numbers with care:

- They come from one small API, one story and three suites. The story, the API and the bugs were all written for this project.
- The suites were scored as generated, without human review.
- The two missed bugs are passwords compared without regard to upper and lower case, and only the first 8 characters of a password being checked. The story asks for neither check, so no test covers them.

## Project tests

```powershell
python manage.py test
```

They need no API key, worker or Redis, and never call Gemini.

| Path | Contents |
|---|---|
| `stories/generator.py`, `schemas.py`, `llm.py` | Asking Gemini for test cases and checking its answers |
| `stories/builder.py` | Test cases to pytest |
| `stories/sandbox.py`, `sandbox_child.py` | Running the tests safely |
| `stories/tasks.py`, `repair.py`, `analyzer.py` | Background runs, repair and explanations |
| `stories/stats.py`, `evaluation.py` | Dashboard numbers and the evaluation |
| `stories/suggestions.py` | Examples, suggested checks and the story draft written by Gemini |
| `templates/`, `static/` | The pages, their look and their motion |
| `sample_app/app.py` | The API under test |

## Limitations

- **There is no login.** Anyone who can open the site can spend your Gemini quota and start test runs. Keep it on your own computer, or put it behind something that asks for a password.
- The database is SQLite, which suits one person. Use PostgreSQL for several users.
- Story text, scripts and failure logs are sent to Google. Check the Gemini API terms before using private material, especially on the free tier.
- The free Gemini tier has a limit. Once it is reached the app says so, and generating, repairing and explaining stop working until it resets. During this project that meant a wait of about half an hour.
- The explanations are Gemini's best guess. Check them against the log.

Possible next steps: coverage reports, other test frameworks, and running from CI.
