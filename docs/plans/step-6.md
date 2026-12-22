# Step 6: background jobs

Branch `step-6-jobs`, from `main` once step 5 is merged. I'll check the branch and HEAD before each commit. Tests come first in every phase (RED, then GREEN), with one commit per phase and each phase under 20 minutes. If a phase runs over, I commit the part that passes and split the rest. Nothing is pushed. **After each phase I stop with a 3-line summary (what was built, test count, anything open) and wait for you.**

I planned this myself, without subagents. I checked it against `CLAUDE.md`, `docs/build-plan.md`, `docs/design/system-design.md` (sections 2, 4 and 9), the step 3, 4 and 5 plans, `docs/decisions/postgres-hosting.md` (sections 5 and 6), and the code in `tracker/`.

## 1. Context

Steps 3 and 4 store reports, but nothing processes them afterwards. The tables for hourly counts, alert rules, the alert log and audit exports exist and are empty, and nothing is ever deleted. Step 6 adds the Celery jobs that:

- count events per issue per hour;
- decide which issues deserve an alert (new, regressed, spiking) and record it as `pending`. **Step 7 sends the emails**;
- delete expired reports;
- copy the audit log to write-once storage, which is the real 6-year guarantee.

When this step is done:

- every job runs as its own database role, with the grants step 3 made;
- every job can run twice, late, or at the same time as itself without harm;
- cleanup can't touch the audit tables, `apps` or `app_keys`, even if its code is wrong;
- no job logs a stored value;
- coverage stays at 80% or more.

## 2. What the code changes about the design

Checked in the code, and the plan follows it.

| # | Found | Effect here |
|---|---|---|
| F1 | `alert_rules` is empty, and only `screens` may insert into it (`access/migrations/0001_grants.py`). Screens arrive in step 8. | Without rules, no alert would ever be raised. A migration adds the three default rules (D4). |
| F2 | `alert_rules` allows two rules for the same kind, app and environment. | The jobs couldn't tell which applies. The same migration makes them unique (D4). |
| F3 | Alert log rows are deleted after 13 months, but an active issue can live longer. "New issue with no alert yet" would then be true again. | An old issue would be announced as new. Alerts look back 72 hours only (D5). |
| F4 | The design recomputes only the current and previous hour. | A worker that is down for over an hour leaves holes in the counts for good. The rollup starts from the last hour it stored (D3). |
| F5 | The cleanup role has `DELETE` but no `UPDATE`, and Postgres requires `UPDATE` for `SELECT ... FOR UPDATE`. | No `SKIP LOCKED` in cleanup. Plain batched deletes with a lock timeout instead. |
| F6 | Cleanup can't lower `issues.event_count`. | The count means "ever seen", not "still stored". Step 8 must label it that way. |
| F7 | Celery logs a failed task's exception text and traceback, and a database error's text can quote a row (S8). | The jobs have their own logging and fixed log lines (D7). |
| F8 | Celery closes the database connection after every task unless `CELERY_DB_REUSE_MAX` is set. | Each task opens a new connection, limited by `connect_timeout`. That is fine at these rates, and avoids the hung-connection limit in `tracker/README.md`. |
| F9 | Each receiver task holds 2 workers × 4 threads = **8** connections (`gunicorn.conf.py`), not the 3 in the design's budget. | 6 tasks is 48, not 18, and a deploy can double it. See "Connection budget" in section 5. |
| F10 | `audit_exports.first_audit_id` is unique, and the worker can only insert and read there. | A range can't be recorded twice under the same first ID, so the late-row repair starts at the range's second row (section 5). |
| F11 | `config/settings/base.py` requires a database user, password and both secrets. | Beat needs none of them, so its schedule lives in a plain Celery module that doesn't load Django (D2). |

## 3. Decisions I need from you

These are separate from the open team questions in section 4. Approving this plan accepts the recommendations.

| # | Decision | Recommendation |
|---|---|---|
| D1 | **Code layout** | A new Django app, `tracker/jobs/`, with no models. Pure job modules hold their own SQL: `rollup.py`, `alerts.py`, `spikes.py`, `cleanup.py`, `audit_export.py`. `tasks.py` holds thin Celery tasks, `celery_app.py` the workers' app, and `schedule.py` the schedule beat runs, without Django. The settings module is `config/settings/jobs.py`. |
| D2 | **Two worker processes, one per database role** | `jobs` queue: a worker logged in as `tracker_worker`, 2 processes. `cleanup` queue: a second worker logged in as `tracker_cleanup`, 1 process. Neither has the other's password, so code that can write alerts can't delete events. Each task checks its role first, as the receiver does (`WrongRole`). The cost is one more small ECS service. **Beat is a third service of its own**: one task, the same image, running `celery -A jobs.schedule beat`. It opens no database connection and holds no database password or Django secret, only the broker URL. |
| D3 | **Rollup catch-up** | Each run recomputes from the earlier of the previous hour and the newest hour stored, up to 7 days back. It writes only counts that changed. No new table is needed. |
| D4 | **Default rules and uniqueness** | Migration `alerts/0004`: two partial unique indexes (one rule per kind and environment for all apps, one per kind, app and environment), and three production rules for all apps: new issue; regression with a 24-hour cooldown; spike with 5×, at least 20 events and a 6-hour cooldown. `updated_by` is `system`. An app's own rule replaces the general one, even when disabled. |
| D5 | **Which issues can alert** | Unresolved issues only, first seen or regressed in the last 72 hours. After an outage longer than that, older ones are skipped and stay visible on the screens. |
| D6 | **What `window_start` means** | New issue: the issue's `first_seen`, so once ever. Regression: its `regressed_at`. Spike: the start of the current hour. The existing unique constraint then stops doubles. A regression inside its cooldown is stored as `suppressed`; a spike inside its cooldown isn't stored. |
| D7 | **Logging** | Celery's own logging setup is replaced, and its task and trace loggers are dropped. Each run writes one fixed line: job, status, duration and row counts. A failure adds the error class, SQLSTATE and constraint name, using the receiver's `describe`. Step 10's alarms read these lines. |
| D8 | **Overlapping runs** | Each job takes a Postgres advisory lock (core Postgres, no grant needed). A second run logs `skipped` and stops. Scheduled messages also expire after one interval, so a backlog never piles up. |
| D9 | **Audit export timing** | Rows are exported once they are at least 1 hour old. IDs can commit out of order, and the worker's `SELECT`-only grant doesn't let it lock the table. Each run also looks for rows that turned up late in the last 7 days, **exports them in a repair file** and logs a warning with the number. New rows are exported first, so a late row never holds them up. |
| D10 | **S3 now or in step 10** | Build the S3 writer now with `boto3`, tested against `moto` (a fake S3, development only). With no bucket set, the job logs `disabled` as a warning on each run. The bucket, its lock and its key policy are step 10. |
| D11 | **New pins** | `celery` moves from the dev requirements to `tracker/requirements.txt`, same version (5.7.0). Add `boto3`, and `moto` for tests, with exact versions checked when installing. The installed kombu 5.7 accepts redis-py 8.2.1. |
| D12 | **First cleanup in a new environment** | `manage.py cleanup_reports --dry-run` prints how many rows each step would delete, without deleting. |

## 4. Open team questions, and how the code stays neutral

None of these block building step 6. The first two block turning it on in production.

| Team question | How step 6 handles it |
|---|---|
| Event retention period | `EVENT_RETENTION_DAYS`, default 90. Settings refuse anything outside 30 to 730, so a typo can't delete last week's reports |
| Object Lock in compliance mode for 6 years | The writer sends a retention date only when `AUDIT_EXPORT_LOCK_MODE` is set (`COMPLIANCE` or `GOVERNANCE`; default none) |
| Retention for hourly counts and `alert_log` | `HOURLY_COUNT_RETENTION_DAYS` and `ALERT_LOG_RETENTION_DAYS`, default 395 (13 months) |
| Spike thresholds and cooldowns | Rows in `alert_rules`, changed on the screens in step 8 |
| Partitioning events | None. Cleanup logs how long it took and whether it finished, so the need would show |
| Redis hosting | `JOBS_BROKER_URL` accepts `redis://` on loopback and `rediss://` elsewhere, through the existing `check_redis_url` |
| Production receiving staging reports | Default rules cover production only |

## 5. Design

**Schedule** (Celery beat, UTC)

| Job | Role | When |
|---|---|---|
| Rollup | worker | Every 5 minutes |
| New issue and regression check | worker | Every minute |
| Spike check | worker | Every 10 minutes |
| Audit export | worker | Daily, 02:15 |
| Cleanup | cleanup | Daily, 03:15 |

Beat runs exactly once. If two ever ran, D8 makes the extra run harmless. Messages carry no arguments at all in this step.

**Time.** Every job takes `now` as a parameter, which defaults to the database's clock. Tests pass their own, so nothing patches the clock.

**Rollup.** Groups `events` by issue and UTC hour from the start hour (D3), then inserts with `ON CONFLICT ... DO UPDATE` where the count differs. It uses the `received_at` index.

**Alert check.** For each enabled rule, picks matching issues (D5) with no `alert_log` row for that `window_start`, and inserts `pending` or `suppressed`. The query narrows on `last_seen`, which is indexed and never earlier than `first_seen` or `regressed_at`.

**Spike check.** An issue spikes when its last 60 minutes hold at least `spike_min_count` events, and at least `spike_multiplier` times its baseline.

- **Start point.** The later of `first_seen` and `regressed_at`. The check is skipped until 24 hours after it, so a regressed issue is treated like a new one.
- **Baseline.** The median count for the same UTC hour on up to 7 previous days, using only hours that began at or after the start point. Hours before it are left out, not counted as 0. After it, an hour with no stored count is a real quiet hour and counts as 0.
- **Two hours.** The last 60 minutes usually span two clock hours, so both medians are computed and the **higher** is used. That avoids a false alert when a busy hour begins.
- **No full hour to compare yet.** Just after 24 hours, there may be none. The issue is then skipped until the next run that has one.
- **Fresh counts.** The spike task runs the rollup first, so hours missed during an outage aren't mistaken for quiet ones.

**Cleanup.** In this order, each batch in its own transaction with a lock timeout and a short pause:

1. events with `received_at` before the cutoff, 5,000 at a time;
2. issues with `last_seen` before the cutoff and no events;
3. old hourly counts;
4. old alert log rows.

It stops after 30 minutes and logs `incomplete`; the next run carries on. If the receiver is writing to an issue as cleanup deletes it, one waits for the other's row lock. Either `last_seen` has moved and the delete skips it, or the receiver finds the issue gone and answers 503, and the catcher's retry stores it. Step 4 built that path (`IssueGone`).

**Audit export.** Up to 50,000 rows per file, repeated until none are left.

1. Take the rows that no recorded range covers, up to the newest row over 1 hour old. Normally these all come after the last exported ID.
2. Build UTF-8 JSON Lines. The first line describes the file: format version, kind (`export` or `repair`), first and last ID, row count, and the checksum of the last file recorded before it. The chain follows the order files were recorded, not the ID order.
3. Write to S3 with its SHA-256. The name holds the UTC time, the range and part of the checksum, so a second try at the same range never meets the first one's name. Overwriting is refused anyway.
4. Insert the `audit_exports` row.

Gaps in IDs are normal, since a rolled-back insert uses one up.

**Late rows.** A row is late if its transaction was open for over an hour and committed after higher IDs were exported. After the new exports, each run looks back over 7 days of exports for two cases:

- **Between two recorded ranges.** No range covers it, so step 1 already picks it up, in a file of its own.
- **Inside a recorded range.** The range now holds more rows in the database than its `row_count`. The worker can't tell which row is new, because it can't read S3. It exports **the whole range again except its first row**, which is certain to be in the original file because that file starts with it. The repair's `first_audit_id` is the range's second row.

A range needs a repair only if its count differs **and** no export already starts at its second row. So a repair happens once. If another row turns up later, either the second row has changed, or the repair file's own count is off, and the same rule repairs it.

Checked against step 3, with no migration or new grant:

| Rule in the database | Repair file |
|---|---|
| `first_audit_id` is unique | The second row of a range never started an earlier export, or the repair would already exist |
| `last_audit_id` ≥ `first_audit_id`, `row_count` > 0 | A range with a late row inside it has at least two rows |
| Append-only | The original record is never changed; the repair is a new row |
| Worker grants | Reads `audit_log` and `audit_exports`; inserts exactly the six columns it may |

Each file has its own transaction, so a failed repair can't undo or block a new export. Rows exported twice are identical, since the log is append-only, and a restore matches them by ID.

**A crash between steps 3 and 4** leaves an orphan: a file in S3 with no `audit_exports` row. The next run exports those rows again, so two files name the same previous checksum. The orphan can't be deleted while locked. The chain check handles it like this:

1. Follow the previous checksums back from the newest recorded file. Those files are the chain, and every link must hold.
2. Any other file is an orphan. It passes, with a note, if its own checksum is right, its previous checksum is on the chain, and every row in it is also in a chain file with the same contents.
3. Otherwise the check fails: a broken link, a missing file, or an orphan holding a row the chain doesn't have or has differently.

If the crash was on the newest file and no run has followed, its rows aren't in the chain yet. The check says "unrecorded, waiting for the next run" and fails until that run happens.

`manage.py verify_audit_exports <folder>` runs this on downloaded files and compares the rows with the database, as the readonly role. Its `--without-database` option starts from the files that nothing refers to, for a restore years later. It is the tool for the scheduled restore test.

**Connection budget.** In an ECS rolling deploy, old and new tasks run together, so a service can briefly hold twice its connections. Beat holds none. The screens figure assumes they copy the receiver's 2 × 4 threads, which step 8 decides.

| Service | Steady | All services deploying at once |
|---|---|---|
| Receiver, scaled out: 6 tasks × 8 | 48 | 96 |
| Screens: 2 tasks × 8 | 16 | 32 |
| `jobs` worker: 1 task × 2 | 2 | 4 |
| `cleanup` worker: 1 task × 1 | 1 | 2 |
| Migration, `secure_database`, people, monitoring | 6 | 6 |
| **Total** | **73** | **140** |

Postgres allows 100 connections by default and keeps 3 for superusers, so **97**. The steady state fits. A deploy at full scale doesn't, and even deploying the receiver alone needs 121. With only the minimum 2 receiver tasks, it is 41 steady and 76 with everything deploying, which fits.

For step 10: set `max_connections` to 200, deploy one service at a time, and alarm at 80% of the limit. If the hosting choice doesn't let us raise it (a shared Omni instance, for example), cap the receiver at 3 tasks or add PgBouncer. PgBouncer would need checking against the jobs' session-level locks.

**Celery settings.** JSON only, no result backend, late acknowledgement off (the next scheduled run repeats the work), soft and hard time limits per job. The hard limit also ends a job stuck on a hung Postgres server, which the statement timeout can't do.

## 6. Phases

In each phase: write the tests and watch them fail; implement; run the tracker suite (coverage at least 80%), the root suite and `ruff`; then commit.

**Phase 0: the plan.** This file is already committed on `plans-5-to-11`. Recheck section 9 and note any differences here. Commit: `docs: recheck step 6 plan against step 5`.

**Phase 1: shared database helper and settings**
- `describe`, the statement timeout and the role check move from `receiver/store.py` to `config/database.py`. The TCP options move from `config/settings/receiver.py` to a shared settings file. The receiver uses both, unchanged.
- Tests:
  - all receiver tests still pass untouched;
  - the helper refuses the wrong role, for the worker and for cleanup;
  - each new setting refuses bad values, naming the variable and never the value.
- Commit: `refactor: share the role-checked database cursor and connection limits`.

**Phase 2: Celery app, logging and locks**
- Tests:
  - every scheduled task exists, has a queue, a time limit and an expiry, and takes no arguments;
  - cleanup is the only task on the `cleanup` queue;
  - a job that raises a database error holding a planted value logs its class and SQLSTATE and not the value, from our logger or Celery's;
  - a second run while the lock is held logs `skipped` and changes nothing.
- Commit: `feat: add the Celery app for background jobs`.

**Phase 3: hourly rollup**
- Tests, as the worker role:
  - counts are right across an hour boundary, and in a session with another time zone;
  - running twice changes nothing and writes no rows;
  - a late event in the previous hour is picked up;
  - after a 5-hour gap, every missed hour is filled, including the half-counted one;
  - the catch-up limit holds;
  - counts older than the start hour are never touched, even after their events are deleted.
- Commit: `feat: roll up events into hourly counts`.

**Phase 4: default rules**
- Tests:
  - the migration adds exactly three rules, runs forward and back, and doesn't duplicate or overwrite an existing rule;
  - a second rule for the same kind, app and environment is refused, with and without an app;
  - an app's own rule wins, and a disabled one switches that alert off for that app only.
- Commit: `feat: add default alert rules and allow one per scope`.

**Phase 5: new issue and regression alerts**
- Tests:
  - a new issue gives one `pending` row; running again gives none;
  - staging, ignored and resolved issues give none;
  - an issue older than 72 hours gives none, **even with its alert log row deleted** (F3);
  - a regression alerts; a second within the cooldown is `suppressed`; one after the cooldown alerts;
  - a suppressed row doesn't restart the cooldown;
  - two runs at once, on two connections with the lock bypassed, give one row.
- Commit: `feat: record alerts for new and regressed issues`.

**Phase 6: spike detection**
- Tests, each at its boundary:
  - 19 events don't alert and 20 do;
  - just under and exactly 5 times the baseline;
  - a quiet day after the start point counts as 0, and a day before it isn't counted at all;
  - **a steady issue 2 days old, at 30 events an hour, doesn't alert**;
  - **a steady issue 2 days after regressing doesn't alert**, though it was quiet while resolved;
  - each of those two does alert when its rate rises to 5 times;
  - an issue with no full hour to compare yet is skipped;
  - missed hours after an outage are filled before the check;
  - one busy day out of 7 doesn't move the median;
  - an issue just under and just over 24 hours old, and the same after a regression;
  - a busy hour starting at 09:00 doesn't alert at 09:05 (the two-hour baseline);
  - a spike lasting 7 hours alerts twice with a 6-hour cooldown;
  - an app's own thresholds are used.
- Commit: `feat: detect spikes against the same hour of the last seven days`.

**Phase 7: retention cleanup**
- Tests, as the cleanup role:
  - rows just inside each cutoff stay and rows just outside go;
  - an issue with one remaining event stays;
  - its hourly counts go with it, and its alert log rows stay, without an issue;
  - `audit_log`, `audit_exports`, `apps` (with all three counters) and `app_keys` are identical before and after;
  - deleting works across several batches, and stops at the time limit with `incomplete`;
  - a receiver write racing the delete loses no report (two real connections);
  - the dry run deletes nothing and its numbers match the real run;
  - retention below 30 days is refused at start-up.
- Commit: `feat: delete expired reports in batches as the cleanup role`.

**Phase 8a: audit export files**
- Tests, as the worker role, with an in-memory store:
  - the file holds exactly the expected rows, and the checksum matches;
  - rows under 1 hour old are left for next time;
  - each file links to the previous checksum, and the first has none;
  - ID gaps are fine; an empty log makes no file;
  - a failed write leaves no `audit_exports` row, and the next run exports the same rows.
- Commit: `feat: build chained audit export files`.

**Phase 8b: late rows**
- Tests, as the worker role, in a scratch database with real commits, since audit rows can't be deleted afterwards. One connection holds its insert open while higher IDs are exported, then commits:
  - **a late row inside a range ends up in a repair file**, and so does one between two ranges;
  - new rows are exported in the same run, before the repair;
  - if the repair's write fails, the new export still stands, and the next run repairs;
  - running again makes no second repair;
  - a second late row in the same range is repaired too, both before and after the first repair's starting row;
  - several late rows in one range need one repair;
  - every audit row in the database is in at least one file, checked at the end of every test here;
  - the warning gives the number of late rows and nothing else.
- Commit: `feat: export audit rows that commit late`.

**Phase 8c: S3 writer and chain check**
- Tests, with `moto`:
  - the object, its checksum and, when set, its lock mode and 6-year date;
  - an existing name isn't overwritten, and a retry of the same range gets a new name;
  - no bucket set gives `disabled`;
  - an S3 error is logged as its class only;
  - `verify_audit_exports` accepts a good chain, with and without the database, including one with repair files;
  - **a crash after the S3 write** (the insert is made to fail) leaves two files with the same previous checksum: the check passes and names the orphan;
  - it fails for an orphan with an extra or changed row, for a broken link, and for a missing file;
  - an orphan with no later run is reported as waiting;
  - it never prints row contents.
- Commit: `feat: write audit exports to S3 and verify them`.

**Phase 9a: live run**
- Tests, with real beat and worker processes on the local Redis (database 14, checked as step 4 checks 15) and real logins:
  - stored events become counts and a `pending` alert within a minute;
  - the `jobs` worker can't delete an event, and the `cleanup` worker can't read the audit log;
  - beat starts with only the broker URL set, and no database password or secret;
  - both workers and beat exit cleanly on SIGTERM;
  - the workers' logs hold only fixed lines, after a run over events made from the fake-PHI fixtures;
  - broker messages hold only a task name and Celery's own fields.
- Commit: `test: run the jobs live as their own roles`.

**Phase 9b: in the end-to-end stack**
- Add `jobs`, `cleanup` and `beat` to `e2e/compose.yaml`, on the tracker's network only.
- The sample app uses `development` keys, and the default rules cover production only. So the end-to-end harness adds one more rule: new issues, `development`, all apps. It inserts it as the screens role after migrating. **It exists only in this stack, never in the default rules or a migration.** Step 7 reuses it.
- Tests:
  - before the harness adds its rule, the database holds exactly the three default rules, all for production;
  - an error raised in the sample app becomes an hourly count and a `pending` alert;
  - the broker works over TLS;
  - the scan covers the three new containers' logs and the broker's contents, and finds nothing;
  - a value planted in each new container's log is found.
- Commit: `test: run the jobs in the end-to-end stack`.

**Phase 9c: docs**
- A jobs section in `tracker/README.md` (running them, settings, late rows, orphans, the chain check), the section 7 changes, and notes from the build here.
- Commit: `docs: document the step 6 jobs`.

If a phase needs a new grant, I stop and ask. I don't expect one: every statement above fits the existing map.

## 7. Changes to `system-design.md`

Listed here only. They are made in phase 9c, once you approve.

| Section | Change |
|---|---|
| 1 and 7 | The Celery worker becomes two services, `jobs` and `cleanup`. Beat stays its own service with exactly 1 task, stopped before its replacement starts, with no database access: its arrow goes only to Redis (D2) |
| 3, connection budget | Replaced by the table in section 5: 73 steady and 140 with everything deploying, not about 40. `max_connections` of 200 and one service deployed at a time go to step 10 |
| 4, schedules | The rollup catches up after an outage (D3), exports wait 1 hour, and late rows get a repair file (D9) |
| 4, spike rule | The baseline uses only days since the issue was first seen or last regressed; "days with no events count as 0" applies only after that. The 24-hour skip also follows a regression. The baseline is the higher of the two hours the window spans |
| 2, audit log outside the database | How the chain check treats orphan and repair files |
| 4, cooldown | Alerts look back 72 hours (D5). The global cap of 30 an hour belongs to sending, so it is in step 7 |
| 2, `alert_rules` | One rule per scope, and three default rows (D4) |
| 2, `issues` | `event_count` is a lifetime count (F6) |

## 8. Risks

| Risk | Mitigation |
|---|---|
| Cleanup deletes too much, and it can't be undone | A 30-day minimum, a dry run, boundary tests, a role that can't reach the audit tables, and backups (step 10) |
| Moving receiver code in phase 1 breaks it | A pure move, with every step 4 test unchanged |
| A flood of alerts on first start | The 72-hour look-back, plus step 7's global cap |
| A deploy runs out of database connections, so reports get 503 | The budget above, `max_connections` of 200 and one service at a time (step 10) |
| A late audit row is missed because it took over 7 days to commit | Not realistic: step 8 limits how long a screens transaction may stay open. The restore test compares every row anyway |
| The audit export silently stops | A `disabled` or `failed` line on every run, alarmed on in step 10 |
| Object Lock is switched on by mistake and can't be undone | Off by default. Turning it on needs compliance's approval |
| Beat loses its schedule file on restart and skips a daily run | Both daily jobs catch up on their next run |
| High volume (1 million deletes a day) outruns cleanup | The `incomplete` line shows it. Partitioning remains the answer, as the hosting document says |

## 9. Assumes from step 5

Step 5 is only partly built: its plan and phase 1 (the scan) are committed. Recheck these before building.

- `docker/receiver/Dockerfile` exists and holds all of `tracker/`, so the workers can use the same image with another command.
- `e2e/compose.yaml` runs Redis over TLS. Celery needs its own TLS settings for that (`broker_use_ssl` with the CA file), which the receiver's client didn't.
- The e2e scan lists containers and tables by itself, so new ones are covered.
- The 100 ms Redis timeout held up under TLS (step 5's phase 2 check). If it changed, use the new value here.
- No catcher or receiver bug found in step 5 changed `receiver/store.py`, which phase 1 moves code out of.
- Step 5 left contract behaviour unchanged, apart from the README sentence in C4.

## 10. Verification

```
docker compose up -d --wait postgres redis
uv pip install --python .venv/bin/python -r requirements-dev.txt
.venv/bin/pytest                               # contract + catcher, unchanged
(cd tracker && ../.venv/bin/pytest)            # includes the live jobs; coverage >= 80%
(cd tracker && ../.venv/bin/python manage.py makemigrations --check --dry-run)
(cd e2e && ../.venv/bin/pytest)
```

By hand: start the receiver, both workers and beat. Post a report, and see its hourly count and `pending` alert. Run the cleanup dry run.

Done when:

- all three suites pass three times in a row;
- coverage is at least 80%;
- migrations run forward and back, and the privilege map test passes unchanged;
- phases 0 to 9c are local commits on `step-6-jobs`, with nothing pushed.
