# End-to-end run (step 5)

Runs the real parts together in Docker Compose: a sample Django app and Celery worker with the catcher installed, the receiver under gunicorn, Postgres and Redis. Every value in it is fake. The plan, its decisions and the notes from the build are in [`docs/plans/step-5.md`](../docs/plans/step-5.md).

```
sample-web (gunicorn) --+                         +--> postgres (TLS)
                        +-- HTTP, dev --> receiver +
sample-worker (Celery) -+                         +--> redis (TLS)
        both <--> broker (Redis)
```

## Running it

It needs Docker with Compose, `openssl`, and the repository's virtualenv with the catcher in it. The first image build also needs internet access. From the repository root:

```bash
uv pip install --python .venv/bin/python -r requirements-dev.txt -e catcher
cd e2e && ../.venv/bin/pytest
```

- **Time.** The whole run takes about 9 minutes on the WSL machine it was built on (396 tests in 9 min 2 s), once the images are built. One file that needs the stack takes about 2 minutes or more, because the stack is started, checked and removed each time.
- **One run at a time, on a machine that isn't busy.** Every run uses the same Compose project, and starting one removes what another left. Some tests measure seconds: with three stacks running side by side, tests failed on time limits they normally keep well within.
- **No silent skips.** If Docker is missing, the tests that need it fail. They never skip.
- **Your development data is separate.** This has its own `compose.yaml`, project name (`omni-error-tracker-e2e`), volumes and secrets, made new for each run. The database and Redis in the root `compose.yaml` are never used.
- **Not part of the other test runs.** The contract and catcher suite and the tracker suite don't start it, and code that runs in its containers isn't in their coverage.

To look at the stack afterwards, leave it running:

```bash
E2E_KEEP=1 ../.venv/bin/pytest tests/test_sample_web.py
docker compose -p omni-error-tracker-e2e port sample-web 8000    # then open /faults/value-error/ there
docker compose -p omni-error-tracker-e2e logs receiver
docker compose -p omni-error-tracker-e2e down -v --remove-orphans  # when you're done
```

`down` leaves the run's folder of certificates and keys, `/tmp/omni-error-tracker-e2e-*`. Delete it, or let the next run do so: starting a run removes both a stack and a folder that were left.

## Why the catcher uses HTTP here

In the local end-to-end run, the catcher uses HTTP only because the environment is `development` and the address is private. Staging and production refuse anything but HTTPS.

So this run says nothing about the catcher's TLS. The catcher's own suite tests that, against a mock receiver. The receiver's connections to Postgres and Redis do use verified TLS here.

## What it tests

- **Reports arrive.** Each of the 14 catcher cases that should be reported is stored once, with the expected error type, route and task. An error logged without an exception sends nothing.
- **Grouping.** One error raised five times, across both gunicorn workers, is one issue with a count of 5. A different error type or function is another issue. Different patients in the URL of one view are one issue. Two tasks that share their top 3 in-app frames are one issue; two that share only 2 are two.
- **Duplicates.** A report the catcher sent again after a timeout, and a report posted twice, are each stored once.
- **Counters.** 35 receiver fixtures, posted unscrubbed as an out-of-date catcher would, get the contract's answers: 15 are scrubbed and stored, 20 are rejected, and each is counted once. The sample app's own three counters stay at 0.
- **Fake PHI.** After those cases and fixtures were sent, a scan found none of the fixtures' fake-PHI values (known gaps left out), app keys or run secrets in the places below. The key hashes were only in `app_keys`, which is meant to hold them. The scan runs again when all tests are done.
  - every column of every table in the `tracker` database, except Postgres's own system tables;
  - the log of every container, one-off ones included;
  - the tracker's Redis: its keys, values and slow log;
  - files in `/tmp` and `/dev/shm` in the receiver and sample containers.
- **The scan can fail.** 20 planted values, each its own, are found in the places they were put: two table columns, Redis, the logs of the six long-running containers, temp files and a stored report. All but one look like an SSN; other forms are tested on text alone, in `tests/test_scan.py`.
- **Outages.** With the receiver stopped, and with it paused for about 10 seconds, pages and tasks of both apps took under 1 second each, and their medians were at most 0.25 seconds above normal. New errors were stored afterwards without restarting the apps.
- **Stopping.** With the receiver paused and reports waiting, both apps exited with code 0 inside Docker's 10-second limit, and no report was stored twice. In the runs so far on a quiet machine, the web app took about 3 seconds and the worker 4 to 5. In those runs, 2 of the 5 errors raised in each app were stored, and 3 were lost. The test prints those two figures but doesn't require them. It does require that both processes of each app log how many reports they couldn't send, and that the counts add up to all 5. They count the 2 that were being sent, which arrived after all.

## What it doesn't test

A clean scan means that these fake values weren't found in these places on this run. It isn't proof that patient data can never reach the tracker.

**Outside this run**

- **Real apps' own logs.** Django, Celery and `logger.exception` can write an error's text to the app's own log, and so to CloudWatch. This project neither causes nor prevents that. The sample app's loggers leave out all message text so that the scan can check the catcher's lines, so a clean `sample-web` or `sample-worker` log says nothing about a real app's.
- **Names in code.** A patient's name in a class, function, file or task name can't be recognised, so it is sent and stored. One test sends a made-up name in a function name and finds it in the database. The contract lists what else scrubbing can't catch ([`contract/README.md`](../contract/README.md)).
- **The contract's known gaps.** Its five `known_gap` fixtures are neither sent nor looked for. Four are names in code. The fifth is a name in a real URL, which the receiver can't recognise either: only the catcher never reading the URL prevents it.
- **Screens, alerts and background jobs.** They don't exist until steps 6 to 8.
- **Production's setup.** There is no load balancer, no HTTPS to the receiver, and only one sample app.

**Tables that are still empty**

"Every table" includes empty ones. Nothing in this stack writes to these, so the scan is no evidence about them:

- `audit_log`
- `audit_exports`
- `alert_log`
- `issue_hourly_counts`

`alert_rules` holds only the three default rules, which a migration adds. No report reaches it, so it is no evidence either.

**What the scan doesn't recognise or read**

- A 5-digit record number on its own. It is found only next to the word before it, as in `patients/12345`, because five digits alone would match ordinary counts and IDs.
- A value in base64, compressed, or in any encoding other than URL encoding and JSON escapes.
- A value that was stored and then changed or deleted before the scan. It reads each table as it is at that moment, not its history or Postgres's files.
- Other Postgres databases. It reads only `tracker`, the one the receiver uses.
- Postgres's own system tables. Its planner statistics can hold sample values from other tables.
- Redis keys that came and went before the scan. It reads the keys that exist at that moment, and the slow log.
- The data in the sample app's own broker, which isn't part of the tracker. Task arguments hold fake PHI and pass through it, as in any Celery app. Its log is read.
- Temp files the sample apps write while they are stopping. They are in memory (`tmpfs`) and go when the container stops, so the scan reads files just before that, and only the log afterwards.

**Outages**

- The timings come from a handful of requests and tasks in each round (1 to 6 of each kind), not from load.
- Memory, thread and connection leaks during a long outage aren't measured. Watch for them in the pilot.
- A refused connection and a full queue of 100 reports are tested in the catcher's own suite, not here.
- The stopping test shows that every process has a report on its way when the apps are stopped, and the processes' own warnings give the number not sent. "Lost" means the errors raised less the reports stored.
