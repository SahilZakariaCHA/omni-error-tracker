# Step 2: error catcher

Merged into `main` as `ca512d9` on 2026-12-18.

## Summary

Adds `omni-error-catcher` (import `omni_error_catcher`), the package each Django app installs to catch errors, build v1 reports and send them to the receiver. It has no runtime dependencies. It never slows, crashes or blocks the app, and reports carry only what the v1 contract allows.

The receiver doesn't exist yet (step 4), so everything is tested against a local mock receiver.

Full documentation: [`catcher/README.md`](../../catcher/README.md).

## Commits

| Commit | Subject |
|---|---|
| `a935b50` | feat: add catcher package with contract copies and settings |
| `7df1327` | feat: build, scrub and truncate v1 reports |
| `9daed89` | feat: send reports from a background thread over one connection |
| `1ad3e38` | test: finish each sender before the next test |
| `6e46bc9` | feat: catch Django request errors and logged exceptions |
| `cd3f347` | feat: catch Celery task failures and keep task names |
| `df60263` | fix: keep library paths from layered environments and tolerate odd request objects |
| `4ff14b4` | test: run the catcher in gunicorn and Celery prefork, and check its speed |
| `8663be0` | fix: never let a broken catcher stop Django starting |
| `721b598` | fix: address the step 2 security and code review findings |
| `89385fd` | fix: read answers that close the connection, and narrow refused project roots |
| `37f871a` | fix: refuse every home-holding folder as project root, and steady two tests |
| `ed57f12` | docs: record the last review's low findings as known limits |

## What it does

### Setup

- Add `omni_error_catcher` to `INSTALLED_APPS`, and its route middleware to `MIDDLEWARE`.
- Settings come from `OMNI_ERROR_ENABLED`, `OMNI_ERROR_URL`, `OMNI_ERROR_KEY`, `OMNI_ERROR_APP`, `OMNI_ERROR_ENVIRONMENT`, and optionally `OMNI_ERROR_PROJECT_ROOT` (defaults to `BASE_DIR`).
- A missing or invalid setting leaves the catcher off, with one warning naming the variable but never its value. Any other startup failure also leaves it off with one warning; it never stops Django starting.
- Django isn't a declared dependency, so installing the catcher can't change an app's Django version.
- The contract's `protocol.json` and `report.schema.json` ship inside the package. A test checks they are byte-for-byte equal to `contract/v1/`.

### Catching

| Source | Hook |
|---|---|
| Django requests | `got_request_exception`, sync and async |
| Celery tasks | `task_failure`. Prefers the live exception, because Celery substitutes one for unpicklable exceptions. Retries and a task's `throws` aren't reported |
| Logged exceptions | A root logging handler at ERROR, re-attached after Celery resets logging |

- Loggers that would duplicate a signalled failure are skipped: `django.request`, `django.security`, `celery.app.trace`, `celery.worker.request` and the catcher's own.
- The same exception object reported again within 60 seconds is sent once. The catcher remembers recent exceptions itself and never changes the app's exceptions.
- On the app's thread, only type names, file paths, function names and line numbers are copied. No exception, frame or request object is queued.

### Building reports

Allowlist, then format check against the schema's patterns, then scrub with the contract's rules, then truncate to 50 frames while keeping the fingerprint's frames.

- **Routes:** the resolver pattern only, with converters dropped. Simple regex groups become `<name>` or `<var>`; anything else is `null`.
- **Paths:** the longest matching root is stripped (project, library or standard library), including symlinked paths. With no match, the file is `<redacted>`.
- **Refused project roots:** folders that hold home folders: `/`, `/root`, `/mnt`, `/mnt/<drive>`, and any folder named `home` or `Users`, ignoring case. A single user's folder, such as `/home/jane`, is allowed, because all of it is stripped.

### Sending

- One daemon thread per process owns a single persistent connection (`http.client`, TLS 1.2+, never follows redirects). It starts with the catcher and again in each forked process.
- Queue limit 100; a full queue drops the report.
- 5 seconds per network operation, 10 seconds per attempt in all.
- Answers follow the contract: 401 pauses for 5 minutes with one warning; 429 waits for `Retry-After` (1–60 s, 60 if unreadable); 5xx and network errors retry after about 1 s then 4 s; at most 3 attempts.
- **Plain HTTP:** only in `development`, and only to loopback or private (RFC 1918) addresses, checked after DNS resolution. Each local address is tried in turn and public ones are skipped. A name with no local address drops the report at once, with one warning.
- Up to 2 seconds of flushing at exit, through `atexit` and Celery's shutdown signals. The flush is final.
- The catcher's own warnings are fixed text, never an exception message, response body or setting value.

## Review rounds

Each round reviewed only the new commits. Findings were shown before anything was fixed.

### Round 1: security and code review of the whole branch

Fixed in `721b598`:

| # | Finding | Resolution |
|---|---|---|
| 1 | A second `start()` rebuilt a running catcher | Second call is a no-op; a failed start warns once |
| 2 | Duplicate detection wrote a marker into the app's exceptions | Catcher keeps its own table; exceptions are left untouched |
| 3 | Plain HTTP in development could go to any host | Loopback and RFC 1918 addresses only, checked after DNS |
| 4 | Timing test had a 0.5 ms floor | Floor raised to 2 ms |
| 5 | "Receiver down" and "silent" tests passed with the catcher off | Tests assert the catcher is running and reports are queued |
| 6 | `/mnt/c/Users` and other home-style roots accepted | Refused |
| 7 | A 401 pause cut short at shutdown counted as a drop; flush permanence undocumented | Not counted; flush documented as final |
| 8 | No total time limit per attempt | 10 s per attempt |
| 9, 10 | Sender thread started on an app thread; `atexit` couldn't start one | Started at install and after fork |
| 11 | Celery signal without an exception reported an unrelated live one | Reports nothing |
| 12 | Unused state and a duplicate flush constant | Removed |
| 13 | gunicorn test relied on a fixed sleep | Checks after a graceful stop |
| 14 | gevent and eventlet untested | Recorded as a known limit |
| 15 | A 429 on the last attempt still waits | Recorded as a known limit |

Tests added: `raise X from Y` and implicit chains, `start()` called twice, and the 60-second duplicate window.

### Round 2: review of `721b598`

Fixed in `89385fd`:

| # | Severity | Finding | Resolution |
|---|---|---|---|
| A | Medium | An answer sent with `Connection: close` could be lost, so an accepted report was sent again. A regression from round 1 | Reads through the socket's own file, which stays open until the answer is read |
| B | Medium | A refused plain-HTTP address was retried like a network error | Dropped at once |
| C | Medium | Any `/mnt/<name>` was refused, including deployment folders | Only WSL drive folders refused |
| D | Low | A comment overstated thread safety | Corrected |
| E | Low | README didn't say only the last 8 reports are remembered | Added |
| F | Low | Every forked child starts an idle thread | Left as is |
| G | Low | Plain HTTP checked only the first resolved address | Tries each local address |

Decision change: a single user's folder (`/home/<name>`, `/Users/<name>`, `/mnt/<drive>/Users/<name>`) is now allowed as project root. Decision 3 in the plan was updated.

### Round 3: review of `89385fd`

Fixed in `37f871a`:

| # | Severity | Finding | Resolution |
|---|---|---|---|
| 1 | Medium | The refused-root check was case-sensitive, but WSL drives and macOS aren't, so `/mnt/c/users` leaked usernames | Case is ignored |
| 2 | Medium | Other home-holding folders were accepted, such as `/Volumes/Data/Users` | Any folder named `home` or `Users` is refused at any depth |
| 3 | Medium | The `Connection: close` test could be flaky | Test server reads the whole request first |
| 4 | Low | Plain HTTP skips public addresses when a name has both | Documented, with a test |
| 5 | Low | The several-addresses test depended on the machine's IPv6 | Uses a stand-in connection |
| 6 | Low | `//home` and `/home/jane/..` weren't pinned by tests | Tests added |

### Round 4: review of `37f871a`

Approved, with no medium or higher findings. The three low findings were recorded as known limits in `ed57f12` instead of being fixed.

## Known limits

From the catcher README (Known limits, plus the 8-report note from What is reported):

- **gevent and eventlet are untested.** Treat them as unsupported until tested.
- **A 429 on the last attempt still waits.** The report is dropped, but the `Retry-After` wait (up to 60 s) still applies to the next report. Only the background thread waits.
- **Address lookup isn't time-limited.** A slow DNS server can hold up sending, though never the app.
- **Built-in exceptions are kept briefly.** Up to 8 recently reported built-in exceptions stay in memory, with their frames, until newer errors replace them.
- **Only the last 8 reports are remembered** for duplicate detection, so with more than 8 different errors in 60 seconds, a late repeat of an older one is sent again.
- **A project root containing a line break isn't fully checked.** Not realistic for an environment variable or `BASE_DIR`.
- **Test helper limits.** The `Connection: close` test's server has no timeout, so a badly broken transport would hang that test instead of failing it. It also expects a `Content-Length` header.

Also not caught in this step: errors while streaming a response, processes killed outright (SIGKILL, Celery's hard time limit), management commands and scripts, and frontend errors. For an `ExceptionGroup`, only the group itself is reported.

## Waiting on other steps

- **Step 0:** the receiver's real URL and CA, any outbound proxy, the load balancer's idle timeout (must be over 30 s), and the pilot apps' versions, server types and logging setup.
- **Step 4:** real app keys, and a definition of a malformed key. The catcher accepts 1–256 visible ASCII characters without spaces.
- **Team decision:** how the 12 repos install the package. Suggested: a tagged git URL for the pilots, then a private index before step 11.

## Test plan

- [x] `.venv/bin/pytest contract/tests catcher/tests`: 905 passed, three runs in a row, on Python 3.12, Django 5.2.20 and Celery 5.7.0.
- [x] Before the review rounds, also passed on Python 3.10 with Django 4.2 and Celery 5.3, and on Python 3.14 with Django 6.1 and Celery 5.7. Coverage was 95%.
- [x] Real servers: gunicorn with and without `--preload`, and Celery prefork. Every error reported exactly once, and queued reports are flushed at shutdown.
- [x] Receiver down, silent, slow and slow-dripping: requests aren't measurably slower and the app keeps answering.
- [x] Fake-PHI inputs from `catcher_inputs.json`: none of the must-not-appear strings reach the receiver or the catcher's logs.
- [x] Mutation checks: restoring each fixed bug made its new test fail.
- [x] `uvx ruff check catcher` is clean.
- [ ] Rerun on Python 3.10 and 3.14 after the review rounds.
- [ ] Install the built wheel in a pilot app against the real receiver (after step 4).
