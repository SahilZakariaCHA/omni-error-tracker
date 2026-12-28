# Omni error catcher

Catches errors in Django apps and Celery workers and sends them to the Omni error tracker. Reports follow the v1 contract in `contract/README.md`: no error messages, local variables, request data, real URLs or user details. The package needs only the Python standard library.

## Installing

What works today is installing from a local checkout of this repository, into the app's own virtualenv:

```bash
python -m pip install /path/to/omni-error-tracker/catcher
```

How the 12 Omni repos will get the package is undecided (git URL, private index or copied wheel). With a git URL, the requirement line would look like this, but **it is untested**:

```
omni-error-catcher @ git+ssh://git@github.com/<org>/omni-error-tracker@<tag>#subdirectory=catcher
```

Then in the app's settings:

```python
INSTALLED_APPS = [..., "omni_error_catcher"]
MIDDLEWARE = ["omni_error_catcher.middleware.route_middleware", ...]  # first is best
```

The middleware only lets errors that are logged, rather than raised, carry their route. Without it, they are sent with `route: null`.

Supported: Python 3.10+, Django 4.2+, Celery 5.3+, with gunicorn (sync workers, with or without `--preload`) and Celery's prefork pool. gevent, eventlet and uWSGI are untested (see Known limits).

## Settings

These are **environment variables, not Django settings**. Set them in the environment of every process that runs the app, web and Celery worker alike.

| Variable | Value |
|---|---|
| `OMNI_ERROR_ENABLED` | `true` or `false` (also `1`/`0`, `yes`/`no`, `on`/`off`) |
| `OMNI_ERROR_URL` | Receiver origin only, such as `https://errors.example.com`. Plain `http` only when the environment is `development`, and only to a loopback or private (RFC 1918) address |
| `OMNI_ERROR_KEY` | The app key for this app and environment |
| `OMNI_ERROR_APP` | Lowercase name with hyphens, matching the key |
| `OMNI_ERROR_ENVIRONMENT` | `production`, `staging` or `development`, matching the key |
| `OMNI_ERROR_PROJECT_ROOT` | Optional. Folder that app paths are made relative to. Defaults to Django's `BASE_DIR` |

**In `settings.py` they do nothing.** The catcher never reads an `OMNI_ERROR_*` name from Django's settings. If they are only there, the app runs normally, but the catcher stays off and logs `Omni error catcher is off: OMNI_ERROR_ENABLED is missing or invalid.` An `OMNI_ERROR_PROJECT_ROOT` there is ignored without a warning. The only Django setting the catcher reads is `BASE_DIR`.

If a variable is missing or invalid, the catcher stays off and logs one warning per process naming the variable, never its value. The app runs normally. `OMNI_ERROR_ENABLED=false` switches it off without a warning.

If no project root is usable, the catcher still runs, but app files are sent as `<redacted>`, which makes grouping worse. The folders that hold users' home folders are refused, because stripping one would leave the username at the start of every path: `/`, `/root`, `/mnt`, `/mnt/<drive>`, and any folder named `home` or `Users` wherever it is, such as `/home`, `/var/home`, `/mnt/c/Users` or `/Volumes/Data/Users`. Case is ignored, because WSL's Windows drives and macOS ignore it. So a project folder that is itself named `home` or `Users` can't be the root; set `OMNI_ERROR_PROJECT_ROOT` to its parent. A single user's folder, such as `/home/jane` or `/home/app`, is fine: it is stripped from every path, so the name never appears. So are folders inside one, and deployment folders such as `/mnt/efs`.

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

An exception object that is reported and then raised or logged again within 60 seconds is sent once, as when code logs an error and re-raises it. The catcher never changes the app's exceptions: it remembers recent ones itself. Custom exception classes are held by weak reference only. Built-in ones such as `ValueError` can't be, so the last 8 reported are kept in memory until newer errors replace them. Only the last 8 reports are remembered, so if more than 8 different errors are reported within 60 seconds, a late repeat of an older one is sent again. Celery retries are not reported.

**Loggers that don't propagate** (`"propagate": False` in `LOGGING`) never reach the root logger. Add the handler to them:

```python
"handlers": {"omni_errors": {"class": "omni_error_catcher.log_handler.CatcherHandler", "level": "ERROR"}},
"loggers": {"billing": {"handlers": ["console", "omni_errors"], "propagate": False}},
```

**Not caught:** errors raised while a streaming response is being sent, processes killed outright (SIGKILL, Celery's hard time limit), management commands and scripts, and errors in frontend code. For an `ExceptionGroup`, only the group itself is reported.

## Sending

- One background thread per process sends reports over a single HTTPS connection, reconnecting after 30 idle seconds. The thread starts with the catcher, and again in each forked process, so the app's threads never start it.
- Each network operation is limited to 5 seconds, and each attempt to 10 seconds in all, so a receiver that answers very slowly can't hold the thread for long. Looking up the receiver's address is not limited, because Python can't limit it.
- Plain HTTP (development only) resolves the receiver's name first and connects only to loopback or private (RFC 1918) addresses, trying each in turn. If the name also has public addresses, they are skipped. If there are none, each report is dropped at once without retrying, and one warning is logged. In the local end-to-end run, the catcher uses HTTP only because the environment is `development` and the address is private. Staging and production refuse anything but HTTPS.
- The queue holds 100 reports; when it is full, new reports are dropped. The app's threads never wait for the network.
- Answers are handled as the contract says. A 401 pauses sending for 5 minutes, with one warning. A 429 holds back all sending for `Retry-After`, limited to 1–60 seconds (60 if unreadable). Other 4xx, 3xx and unexpected 2xx answers drop the report. 5xx answers, timeouts and connection errors are retried after about 1 and then 4 seconds. Each report gets at most 3 attempts.
- Dropped reports are counted in one warning every 5 minutes at most.
- On shutdown, queued reports get up to 2 seconds to be sent: through `atexit`, and through Celery's shutdown signals for pool processes, which skip `atexit`. This flush is final: from then on, a failed report is dropped instead of retried, and a pause or `Retry-After` ends the sending.
- **Reports waiting at shutdown can be lost** if the receiver isn't answering. When the 2 seconds run out, or a failed answer ends the sending sooner, each process that still has reports logs one warning: `Omni error catcher: N report(s) not sent before shutdown.` It holds only the count. That count includes the report being sent at that moment, which may still arrive. It leaves out reports that a receiver refused or that failed their last attempt: those are in the 401 or "dropped" warnings above. A shutdown with nothing left to send logs nothing. The warning is part of the 2 seconds, though a log handler of the app's own that blocks could still hold up the exit.
- A forked process (gunicorn worker, Celery pool process) starts with its own empty queue, thread and connection.
- Warnings use the `omni_error_catcher` logger and are fixed text, never an exception message, a response body or a setting's value. The catcher never reports its own errors.

## Known limits

- **The catcher's warnings need a log handler.** They go to the `omni_error_catcher` logger. If neither that logger nor the root logger has a handler of the app's own, as with Django's default `LOGGING`, nothing shows any warning logged once the catcher has started. The catcher's own handler on the root logger only sends reports, but because it is there, Python doesn't print the warnings itself. Give one of the two loggers a handler.
- **gevent and eventlet are untested.** The catcher uses a real thread and `queue.SimpleQueue`, which must be monkey-patched before the catcher starts. Treat these workers as unsupported until they have been tested.
- **A 429 on the last attempt still waits.** The contract counts 429s as attempts, so the third one drops the report, but the wait for `Retry-After` (up to 60 seconds) still applies before the next report is sent, because the limit is per key. Only the background thread waits.
- **Address lookup isn't time-limited.** A slow DNS server can hold up sending, though never the app.
- **Built-in exceptions are kept briefly.** Up to 8 recently reported built-in exceptions stay in memory, with their frames, until newer errors replace them (see What is reported).

- **A project root containing a line break isn't fully checked.** A root such as `/x` + newline + `/home` passes the refused-folder check. An environment variable or `BASE_DIR` like that isn't realistic.
- **Test helper limits (tests only).** In `test_transport.py`, the `Connection: close` test's server reads the request with no timeout and doesn't stop on a closed connection. If the transport ever broke so badly that it sent no full request, that test would hang the suite instead of failing. It also expects a `Content-Length` header, which the catcher always sends.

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
