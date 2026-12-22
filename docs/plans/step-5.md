# Step 5: local end-to-end

Branch `step-5-end-to-end`, which already exists and is clean at `5d5615a` (step 4 merged). I check the branch and HEAD before each commit. Tests come first in every phase, with one commit per phase, each phase under 20 minutes. If a phase runs over, I commit the part that passes and split the rest. Nothing is pushed. **After each phase I stop with a 3-line summary (what was built, test count, anything open) and wait for you before the next one.** I planned this without subagents and will build and review it the same way. Once approved, this plan is saved as `docs/plans/step-5.md` and committed first.

## 1. Context

The catcher (step 2) has only been tested against a mock receiver. The receiver (step 4) has only been tested with reports the tests wrote. Neither has run in a container, and the receiver has never used the TLS its settings require off loopback. Step 5 joins the real parts: a sample Django app and Celery worker with the catcher installed, the receiver under gunicorn, Postgres and Redis.

It should show that real errors arrive, group correctly and are stored once, that no fake PHI reaches a table or a container log, that the scan proving this can fail, and that apps don't notice when the receiver is gone.

## 2. Conflicts with the docs

| # | Conflict | What I propose |
|---|---|---|
| C1 | **The receiver won't start with plain Postgres and Redis in Compose.** `config/checks.py` allows unverified TLS, `redis://` and `local-only`/`test-only` secrets only on loopback. In Compose the hosts are `postgres` and `redis`. | Keep the checks. Give both real TLS from a throwaway CA, and generate the secrets on each run (D2). |
| C2 | **"No fake PHI in any container log" depends on the app's own logging too.** Celery logs a failed task's exception text, `logger.exception` logs its message, and Celery's start-up banner lists task names (one fixture name holds an SSN). The catcher neither causes nor prevents this. | The sample app's own loggers print only level, logger and exception class, so every container can be scanned with no exceptions. **The catcher's logger (`omni_error_catcher`) is the exception: it has its own handler that prints the full message and any traceback**, in the web app and the worker, so the scan can catch a leak from the catcher. The docs will say plainly that **real apps' own CloudWatch logs aren't covered by this project**. Raise it in step 9. |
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
| D6 | **Fake PHI source** | Only `catcher_inputs.json`, mounted read-only. A test sends a case's body, headers, cookies and query, and an `X-Sample-Case` header picks the case. |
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

- `docker/receiver/Dockerfile` and a root `.dockerignore`: `tracker/` plus `contract/v1`, non-root, run with `tracker/gunicorn.conf.py`.
- `e2e/compose.yaml`, and `e2e/sample_app/` with its Dockerfile. It installs the catcher from `catcher/` as a real app would. Source files match the fixtures: `records/{views,lookup,models,middleware,tasks,imports}.py`, `billing/services.py`, `exports/tasks.py`.
- `e2e/stack.py`: certificates, secrets, start, stop, pause, logs, database connection.
- `e2e/scan.py`: the PHI scan.
- `e2e/tests/`.

**Start-up order.** Postgres and Redis become healthy. `migrate` runs as the owner, then `secure_database` as the admin. Keys are made with the existing `errors.keys.create_key` in a one-off container. The receiver starts as `tracker_receiver`, then the sample app and worker. Teardown is `down -v` on the e2e project only; `E2E_KEEP=1` leaves it running to look at.

**The scan.** It looks for every `must_not_appear` string, plus the strings the receiver fixtures replace or reject (the same rule as `private_strings` in `tracker/tests/test_receiver_live.py`), the plain app keys and the run's secrets. It ignores case and also tries URL-encoded forms and other SSN and phone separators. It covers:

- every table in `public`, listed from the catalogue rather than by hand, read as the admin;
- the full log of every container, including one-off and exited ones;
- the tracker's Redis keys and values.

A finding names the place and a value's label. If a stock line, such as a path in a Postgres start-up message, matches a technical string, that one string is exempted for that one container, in a commented list.

**Rate limits.** The receiver allows each key 20 reports a second with a burst of 200, and the e2e stack keeps those defaults with the limiter on. A key's bucket starts full, so 200 requests can arrive at once before any 429, and it refills at 1,200 a minute. The most the tests send, if the *whole run* fell within one minute:

| App (one key each) | Reports in the whole run | Requests, counting catcher retries |
|---|---|---|
| `sample-app` | about 80 | under 150 |
| `old-catcher` (direct posts) | about 75: 35 fixtures in phase 4, the same 35 in phase 5, and a few extra | the same, no retries |

So neither can reach the limit. To keep that true:

- the harness counts requests per key in any 60 seconds from the receiver's timestamped log, and fails above 150;
- after every test, a check fails with "receiver answered 429" and the key ID if the log holds any `status=429`. This matters because the catcher retries a 429 quietly, so it would otherwise look like a slow or missing report;
- direct posts check their own status too.

**Pauses.** gunicorn's worker timeout is 30 seconds (`tracker/gunicorn.conf.py`), and its clock keeps running while a container is paused. Every pause goes through one helper with a hard limit of 20 seconds: a timer unpauses the receiver even if the test is stuck, and the test then fails. A test reads the timeout from `gunicorn.conf.py` and checks that the limit stays below it. After each pause, the receiver's log must hold no `WORKER TIMEOUT`.

## 5. Phases

**Phase 0: the plan.** Commit: `docs: add step 5 plan`.

**Phase 1: the scan's text matching** (`e2e/scan.py`, no Docker)
- Tests: finds each planted form (plain, other case, URL-encoded, inside JSON, other separators); clean text gives nothing; the value list is non-empty and covers every fixture input; a finding never prints more than its label and place.
- Commit: `test: add the fake-PHI scan for the end-to-end run`.

**Phase 2: tracker side in Compose**
- Tests:
  - the receiver answers 401 without a key and 202 to a good report;
  - its database session is `tracker_receiver` over TLS (`pg_stat_ssl`);
  - its rate-limit bucket appears in Redis, and it logs no "rate limit store unavailable";
  - plain connections to Postgres (non-TLS) and Redis are refused;
  - `secure_database` has run (the audit tables belong to the audit owner);
  - published ports are on 127.0.0.1 only.
- Commit: `feat: run the receiver, Postgres and Redis in Compose over TLS`.

**Phase 3a: sample web app**
- Tests, one per web and logging case in `catcher_inputs.json`:
  - the app gives its normal answer (500, or 200 for logged errors);
  - exactly one event arrives with the expected `error_type`, `route`, `task` and crash file, and `environment = development`;
  - the error logged without an exception sends nothing;
  - for the full-stack case, the in-app and library frames are right, but not the fixture's exact line numbers, because the stack is real;
  - the app's own loggers print no message text, and the catcher's logger prints its message and traceback in full;
  - `sample-web` can't reach Postgres or the tracker's Redis.
- Commit: `feat: add a sample Django app using the catcher`.

**Phase 3b: sample Celery worker**
- Tests:
  - both Celery cases arrive once each, with the right `task` (`UnknownTask` for the name holding an SSN) and `route` null;
  - an exception logged inside a task carries the task's name;
  - the two logging rules hold in the worker too, where Celery would normally replace the logging setup;
  - `sample-worker` can't reach Postgres or the tracker's Redis.
- Commit: `feat: add a sample Celery worker using the catcher`.

**Phase 4: grouping, duplicates and scrubbed count**
- Grouping:
  - one error raised 5 times gives 1 issue with a count of 5 and 5 events, **with both gunicorn workers proven to have handled at least one**. The app returns its process ID in a response header, and the test requires two different IDs among the five 500s. To make that certain rather than likely, the errors go out as two overlapping pairs plus one, and the view holds each request for half a second: a sync worker handles one request at a time, so a pair must use both workers;
  - a different error type or a different function gives a separate issue;
  - the same view with different patients in the URL gives one issue;
  - two tasks sharing 3 in-app frames give one issue, with both task names on its events; two shallow tasks give two (C4).
- Duplicates:
  - **a real catcher retry:** pause the receiver, raise one error, wait past the catcher's 5-second timeout so it sends again, then unpause after about 8 seconds. The receiver logs 202 at least twice, and there is 1 event with a count of 1;
  - the same report posted twice directly gives 202 both times and 1 event.
- Scrubbed count, using a separate app `old-catcher` for direct posts. Those fixtures share one `event_id` and say `production`, so each copy gets a new ID and this app's name and environment:
  - `sample-app` stays at 0 after all its traffic, including the `UnknownTask` case;
  - `old-catcher` rises by exactly 1 per scrubbed fixture, including the one with several fields, and not for a duplicate;
  - rejected fixtures raise `invalid_report_count` only.
- Commit: `test: check grouping, duplicates and the scrubbed count end to end`.

**Phase 5: no fake PHI anywhere, and proof that the scan works**
- Clean run: this module sends every case and every receiver fixture except the known gaps itself, so it doesn't depend on test order. It then scans everything and finds nothing. It also checks that the scan read something: each long-running container has log lines, expected file names are in `events`, and every table was visited.
- Proof, using planted values the fixtures don't contain, so planting can't spoil or hide the clean result. Each plant has its own value (such as `000-98-7654`), so one can't be found in place of another:
  - **tables:** planted in a text column and in a frames JSON value inside a transaction, found in both, then rolled back and no longer found;
  - **logs:** written to each running container's own output, and found in each one;
  - **the catcher's logger:** in the running web app and worker, one value is logged through `omni_error_catcher` in the message and another in an exception with a traceback. The scan finds all four. That traceback also prints the fake home folder, so the test scans for a clean result first and recreates both containers afterwards;
  - **the whole path:** a report with a planted made-up name in a function name is sent to the receiver. Nothing can scrub it (the contract's known gap), so it is stored, and the scan finds it.
- Commit: `test: scan every table and container log for fake PHI, and prove the scan finds it`.

**Phase 6: receiver stopped**
- Tests:
  - with the receiver stopped, normal pages give 200, failing pages give 500, and tasks finish. Each request takes under 1 second, against a baseline measured first;
  - the same with the receiver paused, which is harder: connections open but never answer;
  - after a restart, a new error is stored without restarting the app;
  - **stopping with reports waiting:** with the receiver paused and unsent reports in both, `sample-web` and `sample-worker` are stopped together. Both must exit with code 0 (137 would mean Docker killed them) in under Docker's 10-second kill timeout, which `compose.yaml` states explicitly. The waiting reports may be lost, because the catcher's shutdown flush is limited to 2 seconds; none may be stored twice;
  - the catcher's log lines match its documented warning texts exactly (such as "dropped N report(s)"), with no traceback, and the logs are still clean.
- Commit: `test: check the sample app is unaffected while the receiver is down`.

**Phase 7: docs**
- New `e2e/README.md`: how to run it, what it proves, what it doesn't (C2, known gaps), and why HTTP is used.
- The HTTP note, in the same words everywhere: the catcher uses HTTP here only because the environment is `development` and the address is private. Staging and production refuse anything but HTTPS.
- Updates to `docs/build-plan.md`, `docs/design/system-design.md` (sections 1, 6 and 7), `tracker/README.md`, `catcher/README.md` and the root `compose.yaml` comment. "Notes from the build" is added to `docs/plans/step-5.md`.
- `contract/README.md`: if phase 4 confirms C4, reword the "same failure reached from two tasks" sentence to say the tasks must share their top 3 in-app frames. The fingerprint rules don't change.
- For step 10: C7, and two settings for Postgres's own log:
  - `log_min_error_statement = panic`, because by default Postgres logs the full text of a failed statement, which can include stored values or a key hash;
  - `log_error_verbosity = terse`, because constraint errors add DETAIL lines that quote the row ("Failing row contains …", "Key (…)=(…) already exists").
- Commit: `docs: document the step 5 end-to-end run`.

If a test exposes a bug in the catcher or receiver, I stop and tell you. The fix is its own `fix:` commit with a test in that component's suite.

## 6. Risks

| Risk | Mitigation |
|---|---|
| Reports arrive in the background, so tests could check too early | Poll for the expected count with a deadline, then wait briefly for extras |
| The limiter's 100 ms Redis timeout may be too short for a first TLS handshake, so it fails open | Phase 2 checks for the warning. If it appears, that is a real finding for you, not something to hide in the test |
| Stopping the worker with reports waiting may be slow: each process may flush for 2 seconds | The phase 6 test measures it. If it exceeds 10 seconds, that is a catcher finding for you, and I won't raise the timeout to hide it |
| The pause test depends on timing | It checks the receiver's log for two 202s, so it can't pass without a real duplicate |
| First image build is slow | Dependencies are installed in their own cached layer. The build needs internet access for the Python base image and PyPI |
| Certificates or keys left behind | Temp folder, removed at teardown; `.dockerignore` excludes `.env`, `.git` and `.venv` |

## 7. Verification

```
cd e2e && ../.venv/bin/pytest                       # builds, starts, tests, removes the stack
cd .. && .venv/bin/pytest                           # contract + catcher, unchanged
docker compose up -d --wait postgres redis && (cd tracker && ../.venv/bin/pytest)
(cd tracker && ../.venv/bin/ruff check . ../e2e)
```

By hand: `E2E_KEEP=1`, open a failing page, look at the event row and `docker compose logs`.

Done when the e2e run passes three times in a row from an empty state, both existing suites still pass, phases 0 to 7 are local commits on `step-5-end-to-end`, and nothing is pushed.
