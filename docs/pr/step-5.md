# Step 5: local end-to-end run

Branch `step-5-end-to-end`, not merged yet. It starts from `5d5615a` (step 4 merged).

## Summary

Runs the catcher (step 2) and the receiver (step 4) together for the first time, in Docker Compose: a sample Django app and Celery worker, the receiver under gunicorn, and Postgres and Redis over TLS. The tests check that real errors arrive, are grouped correctly and are stored once, that a scan finds none of the fixtures' fake PHI (known gaps left out), and that both apps keep working while the receiver is down.

One change to the catcher came out of it: reports lost at shutdown are now logged. The receiver's code didn't change, and neither did the contract.

A clean scan means that the fake values weren't found in the places scanned. It isn't proof that patient data can never reach the tracker.

Full documentation, including what isn't tested: [`e2e/README.md`](../../e2e/README.md).

## Commits

The last update to this document is in the commit after these.

| Commit | Subject |
|---|---|
| `fde4c0e` | docs: add step 5 plan |
| `211e65d` | test: add the fake-PHI scan for the end-to-end run |
| `8573344` | docs: apply step 5 review |
| `d6435a2` | docs: narrow the step 5 traceback exception |
| `71ee92d` | feat: run the receiver, Postgres and Redis in Compose over TLS |
| `5172f27` | test: check the receiver's and Postgres's logs in the end-to-end run |
| `fe2dd21` | chore: pin ruff for development |
| `435a914` | feat: add a sample Django app using the catcher |
| `33725ab` | docs: clarify the catcher's install and settings |
| `91b0546` | feat: add a sample Celery worker using the catcher |
| `6e67cab` | test: cover the sample worker in the end-to-end stack checks |
| `1df1912` | test: check grouping and duplicates end to end |
| `1e4bc8e` | test: fail the end-to-end run when gunicorn logs an error or loses a worker |
| `5fee798` | test: recognise a root user given with a group |
| `6eb0cda` | test: check that each error is sent once, not only stored once |
| `cefd014` | test: notice any one value missing from a rejected fixture's scan |
| `ca78b80` | test: wait for late reports before the last end-to-end check |
| `09a24ac` | docs: record that the sample apps' logs will be checked after every test |
| `9763fdc` | test: check the scrubbed and rejected counts end to end |
| `08e2826` | test: make the last check's wait outlast any catcher retry, and test that it is used |
| `9e400b3` | test: count a mismatched app name against the key's own app |
| `2479de0` | test: check the sample apps' own logs after every end-to-end test |
| `4ed087e` | test: prove both receiver workers connected to Redis |
| `52fa8d3` | test: prove the user's details were on the request when the error happened |
| `5837903` | test: scan every table, container log and Redis for fake PHI |
| `9315b5d` | test: recognise a phone number after a country code, and a URL without its outer slashes |
| `69423aa` | test: scan everything again after the last end-to-end test |
| `fafd6f3` | test: recognise the fixtures' birth dates in other common formats |
| `7f58bb2` | test: scan the files in the receiver's and sample apps' temp folders |
| `411a740` | test: scan the slow log of the tracker's Redis |
| `98299d4` | docs: record the end-to-end scan's known limits |
| `6a22c92` | test: prove the end-to-end scan finds planted values |
| `59f4dc0` | test: recognise a value split by an escaped line break or tab |
| `c94ef9c` | test: scan what the sample apps log as they stop, and check every column was read |
| `bc8cfe9` | docs: record that temp files written while stopping aren't scanned |
| `ad85249` | test: check the sample app is unaffected while the receiver is down |
| `65cdd29` | test: compare outage times with normal, and check every logged error |
| `98826c1` | test: check both apps stop cleanly with reports waiting |
| `ad4a3f2` | test: check each stop's own log lines, and which errors a pause stored |
| `91b7961` | docs: record what the outage tests cover and don't |
| `1033a4a` | docs: document the step 5 end-to-end run |
| `4382b58` | fix: log reports lost at shutdown |
| `f334482` | fix: keep the end-to-end run's secrets out of pytest's output, and leave links in /tmp alone |
| `1cce495` | fix: let only the source folders into the image builds |
| `409fae3` | docs: note for step 10 that the receiver's image isn't reproducible yet |
| `741bcdd` | fix: count reports queued behind the flush, and keep counting after one that lost nothing |
| `a7c41b0` | fix: run the last leak scan even if the last log check fails |
| `55cd686` | fix: don't blame the receiver when a sample app's log is empty |
| `96777ef` | refactor: define the end-to-end tests' shared constants once |

## What's in it

| Path | Purpose |
|---|---|
| `catcher/src/omni_error_catcher/sender.py` | One warning per process with the number of reports not sent before shutdown |
| `docker/receiver/Dockerfile`, `.dockerignore` | The receiver's image. It runs without root, and also runs the migrations and admin commands. Only the source folders can enter a build |
| `e2e/compose.yaml` | The stack, with its own project name, networks and volumes |
| `e2e/sample_app/` | The sample Django app and Celery worker, with the catcher installed as a real app would |
| `e2e/stack.py` | Starts, reaches, pauses and removes the stack. Makes its certificates and secrets for each run |
| `e2e/scan.py`, `e2e/places.py` | The fake-PHI scan, and the readers for each place it covers |
| `e2e/log_checks.py` | What must hold in the logs and counters after every test |
| `e2e/tests/` | The tests |

## What was tested

- **Arrival:** each of the 14 catcher cases that should be reported is stored once, with the expected error type, route and task.
- **Grouping:** by error type and function, across both gunicorn workers. Two tasks are one issue only if they share their top 3 in-app frames.
- **Duplicates:** a real retry by the catcher, and a report posted twice, are each stored once.
- **Counters:** 35 unscrubbed receiver fixtures get the contract's answers and are counted once each. The sample app's own counters stay at 0.
- **Fake PHI:** a scan of every table except Postgres's own, every container log, the tracker's Redis and the containers' temp files found none of the fixtures' values (known gaps left out), app keys or run secrets. It does find 20 values planted on purpose.
- **Receiver stopped or paused:** pages and tasks took under 1 second each, and their medians were at most 0.25 seconds above normal.
- **Stopping with reports waiting:** both apps exited with code 0 inside Docker's 10-second limit, and no report was stored twice. Every process logged how many reports it couldn't send, and in each app the counts added up to the 5 errors raised.

From the runs on 2026-12-28. The test requires the last column, but only prints the stored and lost figures. A report being sent when the app stops counts as not sent, but may still arrive. That is why 5 were logged and 3 lost.

| App | Time to stop | Errors raised | Stored | Lost | Logged as not sent |
|---|---|---|---|---|---|
| `sample-web` | 2.6–2.8 s | 5 | 2 | 3 | 5, from two processes |
| `sample-worker` | 3.9–4.7 s | 5 | 2 | 3 | 5, from two processes |

## Changes to earlier docs

- `contract/README.md`: two tasks that reach the same failure are one issue only if they share their top 3 in-app frames. The fingerprint rules didn't change.
- `catcher/README.md`: the warning for reports lost at shutdown, and that the catcher's warnings need a log handler in the app.
- `docs/build-plan.md`, `docs/design/system-design.md`, `tracker/README.md`: where HTTP is used and why, and the settings for step 10. The system design also notes that the receiver's image isn't reproducible yet.

## Known limits

The full list is in [`e2e/README.md`](../../e2e/README.md). The main ones:

- **Real apps' own logs aren't covered.** Django, Celery and `logger.exception` can write an error's text to an app's own CloudWatch log.
- **Names in code are sent and stored.** Nothing can recognise a patient's name in a class, function, file or task name. The receiver can't recognise one in a real URL either: only the catcher never reading the URL prevents that.
- **Five tables are still empty**, so the scan is no evidence about them: `audit_log`, `audit_exports`, `alert_log`, `alert_rules` and `issue_hourly_counts`.
- **The scan reads what exists at that moment**, not a table's history, and doesn't recognise every form of a value.
- **The catcher uses HTTP here**, so this run doesn't test its TLS. In the local end-to-end run, the catcher uses HTTP only because the environment is `development` and the address is private. Staging and production refuse anything but HTTPS.
- **The catcher's warnings need a log handler.** With Django's default `LOGGING`, nothing shows them once the catcher has started.
- **Leaks of memory, threads or connections during a long outage aren't measured.**

## Waiting on other steps

- **Step 9:** the apps' own CloudWatch logs, and names in code.
- **Step 10:** `--bind`, `--no-control-socket` and the two settings for Postgres's log (system design, section 7). Pin the receiver's base image by digest and its packages with hashes. Watch memory, threads and connections in the pilot.

## Test plan

- [x] `cd e2e && ../.venv/bin/pytest`: 396 passed in 9 min 2 s, on 2026-12-28. That was before the commits from `4382b58` on, and there are now 399 tests.
- [x] The stopping test (phase 6b) passed on its own on the final code.
- [x] `.venv/bin/pytest` (contract and catcher): 922 passed.
- [x] `cd tracker && ../.venv/bin/ruff check . ../e2e` and `.venv/bin/ruff check catcher` are clean.
- [x] Breaks made on purpose in throwaway copies. The stopping test failed for each: the catcher waiting forever at shutdown, the web app or the worker ignoring the stop signal, a report sent again after a restart with the same ID or a new one, and no reports waiting. These were made before the catcher's change.
- [x] The full end-to-end run on the final code, three times in a row, which the plan asks for before step 5 is done.
- [x] The tracker suite once more before merging: `docker compose up -d --wait postgres redis && (cd tracker && ../.venv/bin/pytest)`.
