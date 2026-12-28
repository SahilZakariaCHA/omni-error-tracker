# Step 5: local end-to-end

Branch `step-5-end-to-end`, which already exists and is clean at `5d5615a` (step 4 merged). I check the branch and HEAD before each commit. Tests come first in every phase, with one commit per phase, each phase under 20 minutes. If a phase runs over, I commit the part that passes and split the rest. Nothing is pushed. **After each phase I stop with a 3-line summary (what was built, test count, anything open) and wait for you before the next one.** I planned this without subagents and will build and review it the same way. Once approved, this plan is saved as `docs/plans/step-5.md` and committed first.

## 1. Context

The catcher (step 2) has only been tested against a mock receiver. The receiver (step 4) has only been tested with reports the tests wrote. Neither has run in a container, and the receiver has never used the TLS its settings require off loopback. Step 5 joins the real parts: a sample Django app and Celery worker with the catcher installed, the receiver under gunicorn, Postgres and Redis.

It should show that real errors arrive, group correctly and are stored once, that no fake PHI reaches a table or a container log, that the scan proving this can fail, and that apps don't notice when the receiver is gone.

## 2. Conflicts with the docs

| # | Conflict | What I propose |
|---|---|---|
| C1 | **The receiver won't start with plain Postgres and Redis in Compose.** `config/checks.py` allows unverified TLS, `redis://` and `local-only`/`test-only` secrets only on loopback. In Compose the hosts are `postgres` and `redis`. | Keep the checks. Give both real TLS from a throwaway CA, and generate the secrets on each run (D2). |
| C2 | **"No fake PHI in any container log" depends on the app's own logging too.** Celery logs a failed task's exception text, `logger.exception` logs its message, and Celery's start-up banner lists task names (one fixture name holds an SSN). The catcher neither causes nor prevents this. | The sample app's own loggers print only level, logger and exception class, so every container can be scanned with no exceptions. **The catcher's logger (`omni_error_catcher`) is the exception: it has its own handler that prints the full message and any traceback**, in the web app and the worker, so the scan can catch a leak from the catcher. Celery prints its banner straight to stdout, not through a logger, so the worker starts with `celery --quiet -A <app> worker`. The option goes before the subcommand: 5.7.0 refuses `worker --quiet`. The docs will say plainly that **real apps' own CloudWatch logs aren't covered by this project**. Raise it in step 9. |
| C3 | **Catcher traffic should never raise `scrubbed_count`.** The catcher scrubs first, and placeholders don't count. | Check both sides: it stays 0 for the sample app, and rises when the `fake_phi/receiver` reports are posted straight to the receiver, as an out-of-date catcher would. |
| C4 | **Contract README: "The same failure reached from two tasks is one issue."** This holds only if the tasks share at least 3 in-app frames. With a shallower stack, the task's own function is in the fingerprint, so there are two issues. | Test both cases and record it. If the test confirms it, phase 7 rewords that sentence. The fingerprint rules don't change. |
| C5 | **System design section 7 lists "screens" in the local stack.** They don't exist until step 8. | Leave them out and add a note there. |
| C6 | **HTTP.** The build plan and system design say HTTPS everywhere. The development exception is only in the catcher README and the steps 1-2 design. | Note it in the build plan, system design and new e2e README. It forces `development` keys here. |
| C7 | **`gunicorn.conf.py` sets no `bind`,** so in a container it would listen only on 127.0.0.1. | Pass `--bind 0.0.0.0:8000` in the container command. Record it for step 10. |

## 3. Decisions

Approving the plan accepts these.

| # | Decision | Recommendation |
|---|---|---|
| D1 | **Where it lives** | A new top-level `e2e/` with its own `compose.yaml`, project name (`omni-error-tracker-e2e`), volumes and pytest run. The root `compose.yaml` stays the development database, so your local data is never touched. Its "the rest joins in step 5" comment is corrected. |
| D2 | **TLS and secrets** | The harness uses `openssl` to make a CA and certificates per run in a temp folder. A one-shot service installs them with the owners Postgres and Redis need. Postgres uses `verify-full` (`PGSSLROOTCERT`); Redis uses `rediss://` with its plain port off. Nothing is committed. The alternative, one shared network namespace so everything is on 127.0.0.1, is simpler but leaves the TLS path untested until staging. |
| D3 | **Networks** | Postgres and the tracker's Redis are on a network the sample app can't reach. Published ports bind to 127.0.0.1 on free ports. |
| D4 | **The sample app's broker** | A second Redis container. Task arguments hold fake PHI and pass through the broker, as in any Celery app. The tracker's Redis must hold only rate-limit buckets, and a test checks that. |
| D5 | **Where the sample app sits** | In the image at `/home/jane.testpatient/app`, with its virtualenv inside. The two home-folder cases in `catcher_inputs.json` then run for real. |
| D6 | **Fake PHI source** | Only `catcher_inputs.json`, mounted read-only. A test sends a case's body, headers, cookies and query, and an `X-Sample-Case` header picks the case. There is no database to log a user in from, so a sample-app middleware sets `request.user` to a simple object built from the case's `user`. |
| D7 | **Database errors** | The sample app has no database. The `IntegrityError` case raises Django's class with the fixture's text. |
| D8 | **When it runs** | On request: `cd e2e && ../.venv/bin/pytest`. It fails, never skips, if Docker is missing. The other two suites and their 80% coverage gates don't change; code running in containers isn't measured. |

## 4. Design

```
sample-web (gunicorn) --+                         +--> postgres (TLS)
                        +-- HTTP, dev --> receiver +
sample-worker (Celery) -+                         +--> redis (TLS)
        both <--> broker (Redis)
```

**Files**

- `docker/receiver/Dockerfile` and a root `.dockerignore` (`.git`, `**/.env`, `**/.venv`): `tracker/` plus `contract/v1`, non-root, run with `tracker/gunicorn.conf.py`.
- `e2e/compose.yaml`, and `e2e/sample_app/` with its Dockerfile. It installs the catcher from `catcher/` as a real app would, including its middleware, first in `MIDDLEWARE`. Source files match the fixtures: `records/{views,lookup,models,middleware,tasks,imports}.py`, `billing/services.py`, `exports/tasks.py`.
- `e2e/stack.py`: certificates, secrets, start, stop, pause, logs, database connection.
- `e2e/scan.py`: the PHI scan.
- `e2e/tests/`.

**Start-up order.** `down -v --remove-orphans` runs on the e2e project first, because a stack left by `E2E_KEEP=1` or a killed run keeps its old passwords. Postgres and Redis become healthy. `migrate` runs as the owner, then `secure_database` as the admin. Keys are made with the existing `errors.keys.create_key` in a one-off container, which writes them to a file in the run's mounted temp folder and prints nothing. One-off containers never use `--rm`, so their logs stay readable. The receiver starts as `tracker_receiver`, then the sample app and worker. Teardown is `down -v` on the e2e project only; `E2E_KEEP=1` leaves it running to look at.

**The scan.** It looks for every `must_not_appear` string, plus the strings the receiver fixtures replace or reject (the same rule as `private_strings` in `tracker/tests/test_receiver_live.py`), the plain app keys and the run's secrets. In logs and Redis it also looks for each key's hash, as an exact value; the `app_keys` table is meant to hold it. It ignores case and also tries URL-encoded forms and other SSN and phone separators. It covers:

- every table in `public`, listed from the catalogue rather than by hand, read as the admin;
- the full log of every container, including one-off and exited ones, listed by the Compose project label. The scan fails unless the `migrate`, `secure_database` and key containers are among them;
- the tracker's Redis keys and values. A bucket expires 11 seconds after its last use, so a report is sent just before reading, and at least one bucket key must be there.

Recreating a container deletes its log, so each container's log is scanned once more just before that, skipping at most the exact lines of a traceback the test planted (phase 5b), never a value everywhere.

A finding names the place and a value's label. If a stock line, such as a path in a Postgres start-up message, matches a technical string, that one string is exempted for that one container, in a commented list. Only technical strings such as `/usr/lib` may be exempted, never a fake-PHI value.

**Rate limits.** The receiver allows each key 20 reports a second with a burst of 200, and the e2e stack keeps those defaults with the limiter on. A key's bucket starts full, so 200 requests can arrive at once before any 429, and it refills at 1,200 a minute. The most the tests send, if the *whole run* fell within one minute:

| App (one key each) | Reports in the whole run | Requests, counting catcher retries |
|---|---|---|
| `sample-app` | about 90 | under 150 |
| `old-catcher` (direct posts) | about 75: 35 fixtures in phase 4b, the same 35 in phase 5a, and a few extra | the same, no retries |

So neither can reach the limit. To keep that true:

- the harness counts requests per key in any 60 seconds from the receiver's timestamped log, and fails above 150;
- the after-every-test check below fails on any 429;
- direct posts check their own status too.

**After every test,** a check reads the receiver's log and `sample-app`'s counters. The catcher retries a 429 or 5xx quietly and drops a report refused with a 400 or 413, so without this a fault would look like a slow report or like nothing sent. It fails on:

- any `status=429` (with the key ID) or `status=5`, or "unexpected error", "database unavailable", "counter update failed" or "rate limit store unavailable";
- any `app=sample-app` line that isn't `status=202`. The counters alone miss 413, `invalid_json` and `bad_request`. Only lines logged while a test has the receiver stopped or paused are left out, and that test waits for the log to go quiet before it ends;
- any unexplained 401. A refused key is logged with no app name, so the 401 lines must equal the number the tests and the start-up check caused on purpose;
- `scrubbed_count`, `invalid_report_count` or `app_mismatch_count` above 0 for `sample-app`.

It runs once more before teardown, for late reports.

**Pauses.** gunicorn's worker timeout is 30 seconds (`tracker/gunicorn.conf.py`), and its clock keeps running while a container is paused. Every pause goes through one helper with a hard limit of 20 seconds: a timer unpauses the receiver even if the test is stuck, and the test then fails. A test reads the timeout from `gunicorn.conf.py` and checks that the limit stays below it. After each pause, the receiver's log must hold no `WORKER TIMEOUT`.

## 5. Phases

**Phase 0: the plan.** Commit: `docs: add step 5 plan`.

**Phase 1: the scan's text matching** (`e2e/scan.py`, no Docker)
- Tests: finds each planted form (plain, other case, URL-encoded, inside JSON, other separators); clean text gives nothing; the value list is non-empty and covers every fixture input; a finding never prints more than its label and place.
- Commit: `test: add the fake-PHI scan for the end-to-end run`.

**Phase 2a: tracker side in Compose**
- Tests:
  - the receiver answers 401 without a key and 202 to a good report;
  - its database session is `tracker_receiver` over TLS (`pg_stat_ssl`);
  - its rate-limit bucket appears in Redis, and it logs no "rate limit store unavailable";
  - plain connections to Postgres (non-TLS) and Redis are refused;
  - `secure_database` has run (the audit tables belong to the audit owner);
  - published ports are on 127.0.0.1 only.
- Commit: `feat: run the receiver, Postgres and Redis in Compose over TLS`.

**Phase 2b: log checks and Postgres's own log**
- Tests:
  - the after-every-test check, given sample log lines and counters, fails on each thing it lists and passes on a clean log. From here on it runs after every test;
  - the container list includes `migrate`, `secure_database` and the key container, and the key container's log holds no key;
  - the e2e Postgres runs with `log_min_error_statement = panic` and `log_error_verbosity = terse`. An insert holding a planted value breaks a constraint: its error line is in the Postgres log, and the planted value isn't.
- Commit: `test: check the receiver's and Postgres's logs in the end-to-end run`.

**Phase 3a: sample web app**
- Tests, one per web and logging case in `catcher_inputs.json`:
  - the app gives its normal answer (500, or 200 for logged errors);
  - exactly one event arrives with the expected `error_type`, `route`, `task` and crash file, and `environment = development`;
  - the logged-error case expects the route pattern of the view that logs it, not the fixture's `route: null`, which describes an error logged outside a request. The catcher's middleware supplies the route;
  - in the user-details case, the view confirms that `request.user` holds the case's values before it fails;
  - the error logged without an exception sends nothing: no event, and no new `app=sample-app` line of any status in the receiver's log;
  - for the full-stack case, the in-app and library frames are right, but not the fixture's exact line numbers, because the stack is real;
  - the app's own loggers print no message text, and the catcher's logger prints its message and traceback in full;
  - `sample-web` can't reach Postgres or the tracker's Redis.
- Commit: `feat: add a sample Django app using the catcher`.

**Phase 3b: sample Celery worker**
- Tests:
  - both Celery cases arrive once each, with the right `task` (`UnknownTask` for the name holding an SSN) and `route` null;
  - an exception logged inside a task carries the task's name;
  - once the worker is ready and has run the task whose name holds an SSN, its log has lines but neither Celery's banner nor that task name;
  - the two logging rules hold in the worker too, where Celery would normally replace the logging setup;
  - `sample-worker` can't reach Postgres or the tracker's Redis.
- Commit: `feat: add a sample Celery worker using the catcher`.

**Phase 4a: grouping and duplicates**
- Grouping:
  - one error raised 5 times gives 1 issue with a count of 5 and 5 events, **with both gunicorn workers proven to have handled at least one**. The app returns its process ID in a response header, and the test requires two different IDs among the five 500s. To make that certain rather than likely, the errors go out as two overlapping pairs plus one, and the view holds each request for half a second: a sync worker handles one request at a time, so a pair must use both workers;
  - a different error type or a different function gives a separate issue;
  - the same view with different patients in the URL gives one issue;
  - two tasks sharing 3 in-app frames give one issue, with both task names on its events; two shallow tasks give two (C4).
- Duplicates:
  - **a real catcher retry:** pause the receiver, raise one error, wait past the catcher's 5-second timeout so it sends again, then unpause after about 8 seconds. Counting only `app=sample-app` lines logged after the pause began, the receiver logs 202 at least twice. Events rise by exactly 1, and the issue's count is 1;
  - the same report posted twice directly gives 202 both times and 1 event.
- Commit: `test: check grouping and duplicates end to end`.

**Phase 4b: scrubbed and rejected counts**
- Direct posts use a separate app, `old-catcher`. The fixtures share one `event_id` and say `production`, so each copy gets a new ID and this app's name and environment. Two keep the field that holds their fake PHI: `event_id_record_number.json` its `event_id`, and `app_is_a_name.json` its `app`.
- Tests:
  - every fixture gets the `status` and `code` its manifest entry lists;
  - `sample-app`'s three counters are still 0 after all its traffic so far, including the `UnknownTask` case;
  - `old-catcher` rises by exactly 1 per scrubbed fixture, including the one with several fields, and not for a duplicate;
  - `app_is_a_name.json` raises only `app_mismatch_count`, by 1. Each of the other 19 rejected fixtures raises only `invalid_report_count`, by 1.
- Commit: `test: check the scrubbed and rejected counts end to end`.

**Phase 5a: no fake PHI anywhere**
- This module sends every case and every receiver fixture except the known gaps itself, prepared as in phase 4b, so it doesn't depend on test order. It notes the highest event ID and the counters before sending, checks every direct post's status and code, and waits for exactly the expected number of new events and counter rises. Only then does it scan everything and find nothing.
- It also checks that the scan read something: each long-running container has log lines, expected file names are in `events`, every table was visited, and the tracker's Redis holds at least one bucket and nothing but buckets.
- Commit: `test: scan every table, container log and Redis for fake PHI`.

**Phase 5b: proof that the scan works**
- It uses planted values the fixtures don't contain, so planting can't spoil or hide the clean result. Each plant has its own value (such as `000-98-7654`), so one can't be found in place of another:
  - **tables:** planted in a text column and in a frames JSON value inside a transaction, found in both, then rolled back and no longer found;
  - **the tracker's Redis:** one value in a string key and one in a hash field, both found, then deleted and no longer found;
  - **logs:** written to each running container's own output, and found in each one;
  - **the catcher's logger:** in the running web app and worker, one value is logged through `omni_error_catcher` in the message and another in an exception with a traceback. The scan finds all four. That traceback also prints the fake home folder, so the test scans for a clean result first and recreates both containers afterwards. Just before recreating them it scans their logs again for every usual value. This last scan may skip only the exact lines of that one traceback: each is matched whole and skipped once, as often as it was planted. The fake home folder is never exempted as a value, a pattern or for a container, so the same path on any other line is still a finding, and a test proves that. The planted values aren't among the usual values, so nothing else needs skipping;
  - **the whole path:** a report with a planted made-up name in a function name is sent to the receiver. Nothing can scrub it (the contract's known gap), so it is stored, and the scan finds it.
- Commit: `test: prove the end-to-end scan finds planted values`.

**Phase 6a: receiver stopped or paused**
- The catcher warns about drops at most once every 300 seconds per process, so an earlier warning could hide this one. Both sample containers are scanned and recreated just before the receiver-stopped test. The catcher doesn't change.
- Tests:
  - with the receiver stopped, normal pages give 200, failing pages give 500, and tasks finish. Each request takes under 1 second, against a baseline measured first, after the containers are recreated;
  - in that same test, `sample-web` and `sample-worker` each log at least one "dropped N report(s)" line. The test waits for all three attempts to fail: about 6 seconds of back-off plus the attempts themselves, so it polls for up to 30 seconds before restarting the receiver;
  - the same with the receiver paused, which is harder: connections open but never answer;
  - after a restart, a new error is stored without restarting the app;
  - the catcher's log lines match its documented warning texts exactly, with no traceback, and the logs are still clean.
- Commit: `test: check the sample app is unaffected while the receiver is down`.

**Phase 6b: stopping with reports waiting**
- Tests:
  - with the receiver paused, several errors are raised in each app. The receiver's log must show none of them answered before `sample-web` and `sample-worker` are stopped together. Both must exit with code 0 (137 would mean Docker killed them) in under Docker's 10-second kill timeout, which `compose.yaml` states explicitly. The waiting reports may be lost, because the catcher's shutdown flush is limited to 2 seconds, and that loss may not be logged, so no warning is required here; none may be stored twice;
  - any catcher log lines match its documented texts, with no traceback, and the logs are still clean.
- Commit: `test: check both apps stop cleanly with reports waiting`.

**Phase 7: docs**
- New `e2e/README.md`: how to run it, what it proves, what it doesn't (C2, known gaps), and why HTTP is used. It says that "every table" includes empty ones: nothing in step 5 writes to `audit_log`, `audit_exports`, `alert_log`, `alert_rules` or `issue_hourly_counts`, so the result is no evidence about them.
- The HTTP note, in the same words everywhere: the catcher uses HTTP here only because the environment is `development` and the address is private. Staging and production refuse anything but HTTPS.
- Updates to `docs/build-plan.md`, `docs/design/system-design.md` (sections 1, 6 and 7), `tracker/README.md`, `catcher/README.md` and the root `compose.yaml` comment. "Notes from the build" is added to `docs/plans/step-5.md`.
- `catcher/README.md` also says that reports lost at shutdown may not be logged. Whether the catcher should log them is your call, as a separate `fix:`.
- `contract/README.md`: if phase 4a confirms C4, reword the "same failure reached from two tasks" sentence to say the tasks must share their top 3 in-app frames. The fingerprint rules don't change.
- For step 10: C7, and the two settings for Postgres's own log that phase 2b tests:
  - `log_min_error_statement = panic`, because by default Postgres logs the full text of a failed statement, which can include stored values or a key hash;
  - `log_error_verbosity = terse`, because constraint errors add DETAIL lines that quote the row ("Failing row contains …", "Key (…)=(…) already exists");
  - these two don't cover everything: type errors, such as "invalid input syntax", quote the value in the main message, which neither setting removes.
- Commit: `docs: document the step 5 end-to-end run`.

If a test exposes a bug in the catcher or receiver, I stop and tell you. The fix is its own `fix:` commit with a test in that component's suite.

## 6. Risks

| Risk | Mitigation |
|---|---|
| Reports arrive in the background, so tests could check too early | Poll for the expected count with a deadline, then wait briefly for extras |
| The limiter's 100 ms Redis timeout may be too short for a first TLS handshake, so it fails open | Phase 2a checks for the warning, and from phase 2b every test does. If it appears, that is a real finding for you, not something to hide in the test |
| Stopping the worker with reports waiting may be slow: each process may flush for 2 seconds | The phase 6b test measures it. If it exceeds 10 seconds, that is a catcher finding for you, and I won't raise the timeout to hide it |
| The pause test depends on timing | It counts only `sample-app` 202s logged after the pause began and needs at least two, with exactly 1 new event, so it can't pass without a real duplicate |
| First image build is slow | Dependencies are installed in their own cached layer. The build needs internet access for the Python base image and PyPI |
| Certificates or keys left behind | Temp folder, removed at teardown; `.dockerignore` excludes `.git`, `**/.env` and `**/.venv` |

## 7. Verification

```
cd e2e && ../.venv/bin/pytest                       # builds, starts, tests, removes the stack
cd .. && .venv/bin/pytest                           # contract + catcher, unchanged
docker compose up -d --wait postgres redis && (cd tracker && ../.venv/bin/pytest)
(cd tracker && ../.venv/bin/ruff check . ../e2e)
```

By hand: `E2E_KEEP=1`, open a failing page, look at the event row and `docker compose logs`.

Done when the e2e run passes three times in a row from an empty state, both existing suites still pass, phases 0 to 7 are local commits on `step-5-end-to-end`, and nothing is pushed.

## Notes from the build

- **C4 is confirmed (phase 4a).** Two tasks that reach one failure through the same three in-app functions give one issue with a count of 2, and each event keeps its own task name. When they share only two, the third frame the fingerprint uses is the task's own function, so the same failure gives two issues. Phase 7 reworded the sentence in `contract/README.md`.
- **The after-every-test check reads the sample apps' logs too (decided after phase 4a, built in phase 5a).** It also fails on a catcher warning or a traceback in `sample-web`'s or `sample-worker`'s log. Phases 5b, 6a and 6b cause lines like these on purpose, so they declare the ones they expect.
- **Known limits of the scan (from the phase 5a review), for phase 7's README.** The scan doesn't recognise or read these:
  - a 5-digit record number on its own. It is found only next to the word before it, as in `patients/12345`, because five digits alone would match ordinary counts and IDs;
  - a value that was stored and then changed or deleted before the scan. The scan reads each table as it is at that moment, not its history or Postgres's files;
  - other Postgres databases. It reads only `tracker`, the one the receiver uses;
  - Redis keys that came and went before the scan. It reads the keys that exist at that moment, and the slow log;
  - temp files the sample apps write while they are stopping. They are in memory (`tmpfs`) and go when the container stops, so the scan reads files just before that, and only the log afterwards.
- **Outages: what the tests cover, and what they don't (phase 6).**
  - A refused connection is covered in the catcher's own suite, by `test_receiver_that_is_down` (`test_performance.py`) and `test_receiver_that_is_down_is_a_failed_attempt` (`test_transport.py`). A full queue of 100 reports is covered there too, by `test_full_queue_drops_without_blocking` (`test_sender.py`) and `test_receiver_that_never_answers` (`test_performance.py`).
  - Memory, thread and connection leaks during a long outage aren't measured. Watch for them in the pilot.
  - Phase 6b shows that every process has a report on its way when the apps are stopped. Its "lost" figure is the errors raised less the reports stored.
- **The catcher now logs reports lost at shutdown (decided after phase 7).** Until then, reports still waiting when the 2 seconds ran out were lost without a log line. Now each process logs `Omni error catcher: N report(s) not sent before shutdown.`, counting the one being sent. The same line replaces the "dropped" warning when a failed answer ends the sending during shutdown, because that warning is limited to one every 5 minutes and could stay silent. Phase 6b requires the line from every process, with counts that add up to the errors raised.
