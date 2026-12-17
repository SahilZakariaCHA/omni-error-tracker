# Omni error catcher

Catches errors in Django apps and Celery workers and sends them to the Omni error tracker. Reports follow the v1 contract in `contract/README.md`: no error messages, local variables, request data, real URLs or user details. The package needs only the Python standard library.

## Installing

How the 12 Omni repos get the package is still open (git URL, private index or copied wheel). With a git URL:

```
omni-error-catcher @ git+ssh://git@github.com/<org>/omni-error-tracker@<tag>#subdirectory=catcher
```

Then in the app's settings:

```python
INSTALLED_APPS = [..., "omni_error_catcher"]
MIDDLEWARE = ["omni_error_catcher.middleware.route_middleware", ...]  # first is best
```

The middleware only lets errors that are logged, rather than raised, carry their route. Without it, they are sent with `route: null`.

Supported: Python 3.10+, Django 4.2+, Celery 5.3+, with gunicorn (sync workers, with or without `--preload`) and Celery's prefork pool. gevent, eventlet and uWSGI are untested.

## Settings

| Variable | Value |
|---|---|
| `OMNI_ERROR_ENABLED` | `true` or `false` (also `1`/`0`, `yes`/`no`, `on`/`off`) |
| `OMNI_ERROR_URL` | Receiver origin only, such as `https://errors.example.com`. Plain `http` only when the environment is `development` |
| `OMNI_ERROR_KEY` | The app key for this app and environment |
| `OMNI_ERROR_APP` | Lowercase name with hyphens, matching the key |
| `OMNI_ERROR_ENVIRONMENT` | `production`, `staging` or `development`, matching the key |
| `OMNI_ERROR_PROJECT_ROOT` | Optional. Folder that app paths are made relative to. Defaults to Django's `BASE_DIR` |

If a setting is missing or invalid, the catcher stays off and logs one warning per process naming the variable, never its value. The app runs normally. `OMNI_ERROR_ENABLED=false` switches it off without a warning.

If no project root is usable, the catcher still runs, but app files are sent as `<redacted>`, which makes grouping worse. `/`, `/home` and a bare home folder such as `/home/jane` are refused, because they would leave usernames in paths.

## What is reported

| Source | How |
|---|---|
| Unhandled request errors (500s) | Django's `got_request_exception` signal |
| Failed Celery tasks | Celery's `task_failure` signal, except exceptions listed in the task's `throws` |
| Logged errors | A handler on the root logger, for records at ERROR or above that carry an exception |

These are not reported:

- 404, 403 and bad-request responses.
- Records from `django.request`, `celery.app.trace` and `celery.worker.request`, because the signals already report those errors.
- `django.security.*` records, which are mostly bots sending bad Host headers.
- Errors logged without an exception, because only their message would be left.

An exception that is reported and then raised or logged again within 60 seconds is sent once. Celery retries are not reported.

**Loggers that don't propagate** (`"propagate": False` in `LOGGING`) never reach the root logger. Add the handler to them:

```python
"handlers": {"omni_errors": {"class": "omni_error_catcher.log_handler.CatcherHandler", "level": "ERROR"}},
"loggers": {"billing": {"handlers": ["console", "omni_errors"], "propagate": False}},
```

**Not caught:** errors raised while a streaming response is being sent, processes killed outright (SIGKILL, Celery's hard time limit), management commands and scripts, and errors in frontend code. For an `ExceptionGroup`, only the group itself is reported.

## Sending

- One background thread per process sends reports over a single HTTPS connection, reconnecting after 30 idle seconds.
- The queue holds 100 reports; when it is full, new reports are dropped. The app's threads never wait for the network.
- Answers are handled as the contract says. A 401 pauses sending for 5 minutes, with one warning. A 429 holds back all sending for `Retry-After`, limited to 1–60 seconds (60 if unreadable). Other 4xx, 3xx and unexpected 2xx answers drop the report. 5xx answers, timeouts and connection errors are retried after about 1 and then 4 seconds. Each report gets at most 3 attempts.
- Dropped reports are counted in one warning every 5 minutes at most.
- On shutdown, queued reports get up to 2 seconds to be sent: through `atexit`, and through Celery's shutdown signals for pool processes, which skip `atexit`.
- A forked process (gunicorn worker, Celery pool process) starts with its own empty queue, thread and connection.
- Warnings use the `omni_error_catcher` logger and are fixed text, never an exception message, a response body or a setting's value. The catcher never reports its own errors.

## Readings of the contract

Choices made where the contract is silent. None changes the report format.

| Subject | Reading |
|---|---|
| Reports arriving during a 401 pause | Queued, up to the queue limit |
| `Retry-After` missing or not a number | 60 seconds |
| Retry delays | About 1s, then 4s, with jitter |
| A failed attempt on a connection the other side has closed | Counts as an attempt |
| 3xx and 2xx other than 202 | Dropped. Redirects are never followed |
| "Project root" | `OMNI_ERROR_PROJECT_ROOT`, else Django's `BASE_DIR` |
| `in_app` for a frame whose `file` is redacted | Still from the real path |
| Regex routes | Simple patterns only: named and unnamed groups, escaped `.`, `/?` and anchors. Anything else is `null` |
| Errors logged inside a task | `task` set, `route` null |
| What a "malformed" key is | Anything other than 1–256 visible ASCII characters without spaces. Step 4 should define this |

## Developing

From the repository root:

```bash
uv pip install --python .venv/bin/python -r requirements-dev.txt -e catcher
.venv/bin/pytest
```

The copies of `protocol.json` and `report.schema.json` in `src/omni_error_catcher/contract/` must stay byte-for-byte identical to `contract/v1/`. A test fails if they drift. After changing the contract, copy them again.
