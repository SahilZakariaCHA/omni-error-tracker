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
| F4 | The design recomputes only the current and previous hour. | A worker that is down for over an hour leaves holes in the counts for good. The rollup starts from the last hours it stored (D3). |
| F5 | The cleanup role has `DELETE` but no `UPDATE`, and Postgres requires `UPDATE` for `SELECT ... FOR UPDATE`. | No `SKIP LOCKED` in cleanup. Plain batched deletes with a lock timeout instead. |
| F6 | Cleanup can't lower `issues.event_count`. | The count means "ever seen", not "still stored". Step 8 must label it that way. |
| F7 | Celery logs a failed task's exception text and traceback, and a database error's text can quote a row (S8). | The jobs have their own logging and fixed log lines (D7). |
| F8 | Celery closes the database connection after every task unless `CELERY_DB_REUSE_MAX` is set. | Each task opens a new connection, limited by `connect_timeout`. That is fine at these rates, and avoids the hung-connection limit in `tracker/README.md`. |
| F9 | Each receiver task holds 2 workers × 4 threads = **8** connections (`gunicorn.conf.py`), not the 3 in the design's budget. | 6 tasks is 48, not 18, and a deploy can double it. See "Connection budget" in section 5. |
| F10 | `audit_exports.first_audit_id` is unique, and the worker can only insert and read there. | A range can't be recorded twice under the same first ID, so the late-row repair starts at the range's second row (section 5). |
| F11 | `config/settings/base.py` requires a database user, password and both secrets. | Beat needs none of them, so its schedule lives in a plain Celery module that doesn't load Django (D2). The workers never use `KEY_HASH_SECRET`, so phase 1c moves it to the receiver's settings. |

## 3. Decisions I need from you

These are separate from the open team questions in section 4. Approving this plan accepts the recommendations.

| # | Decision | Recommendation |
|---|---|---|
| D1 | **Code layout** | A new Django app, `tracker/jobs/`, with no models. Pure job modules hold their own SQL: `rollup.py`, `alerts.py`, `spikes.py`, `cleanup.py`, `audit_export.py`. `tasks.py` holds thin Celery tasks, `celery_app.py` the workers' app, and `schedule.py` the schedule beat runs, without Django. The settings module is `config/settings/jobs.py`. |
| D2 | **Two worker processes, one per database role** | `jobs` queue: a worker logged in as `tracker_worker`, 2 processes. `cleanup` queue: a second worker logged in as `tracker_cleanup`, 1 process. Neither has the other's password, so code that can write alerts can't delete events. Each task checks its role first, as the receiver does (`WrongRole`). The cost is one more small ECS service. **Beat is a third service of its own**: one task, the same image, running `celery --quiet -A jobs.schedule beat`. It opens no database connection and holds no database password or Django secret, only the broker URL. |
| D3 | **Rollup catch-up** | Each run recomputes from one hour before the newest hour stored, or from the previous hour if that is earlier, up to 8 days back. The extra hour picks up a report that committed just after its hour's last count, right before an outage. With no hour stored, it starts at the oldest event. Hours are done one at a time, oldest first. It writes only counts that changed, and warns if the limit left events uncounted. No new table is needed. |
| D4 | **Default rules and uniqueness** | Migration `alerts/0004`: two partial unique indexes (one rule per kind and environment for all apps, one per kind, app and environment), and three production rules for all apps: new issue; regression with a 24-hour cooldown; spike with 5×, at least 20 events and a 6-hour cooldown. `updated_by` is `system`. An app's own rule replaces the general one, even when disabled. |
| D5 | **Which issues can alert** | Unresolved issues only, first seen or regressed in the last 72 hours. After an outage longer than that, older ones are skipped and stay visible on the screens. |
| D6 | **What `window_start` means** | New issue: the issue's `first_seen`, so once ever. Regression: its `regressed_at`. Spike: the start of the current hour. The existing unique constraint then stops doubles. A regression inside its cooldown is stored as `suppressed`; a spike inside its cooldown isn't stored. **A regression is also stored as `suppressed` if the same check announces the issue as new, or if a `new_issue` alert for it, itself not suppressed, was recorded at or after its `regressed_at`**: the issue came back before its first alert, and one report gives one email. **The cooldown runs from the `created_at` of the last alert of that kind for the issue that wasn't suppressed**, never from `window_start`. |
| D7 | **Logging** | Celery's own logging setup is replaced. Each run writes one fixed line: job, status, duration and row counts. The audit export's line also carries the last checksum and ID (section 5). A failure adds the error class, SQLSTATE and constraint name, using the receiver's `describe`. A job that is killed can't write its line, so the worker's parent process writes it. When beat can't send a job, its line gives the job, `not_sent` and the error class, but only if the name is in our own schedule. Every other Celery line keeps only its level and error class. A worker with the wrong queue for its role writes one fixed message and exits, before any job runs. Two warnings have lines of their own: `cut_short` and late audit rows. Step 10's alarms read these lines. |
| D8 | **Overlapping runs** | Each job takes a Postgres advisory lock (core Postgres, no grant needed). A second run logs `skipped` and stops. The spike check also needs the rollup's lock, and **waits up to 60 seconds** for it instead of skipping (section 5). Scheduled messages also expire after one interval, so a backlog never piles up. |
| D9 | **Audit export timing** | Rows are exported once they are at least 1 hour old. IDs can commit out of order, and the worker's `SELECT`-only grant doesn't let it lock the table. Each run also looks for rows that turned up late, in every range ever recorded, **exports them in files of their own** and logs a warning with the number. New rows are exported first, so a late row never holds them up. |
| D10 | **S3 now or in step 10** | Build the S3 writer now with `boto3`, tested against `moto` (a fake S3, development only). With no bucket set, the job logs `disabled` as a warning on each run. The bucket, its lock and its key policy are step 10. |
| D11 | **New pins** | `celery` moves from the dev requirements to `tracker/requirements.txt`, same version, as `celery[redis]==5.7.0`. Its Redis code imports `packaging`, which only the `redis` extra installs. The extra pins `packaging` 26.3, so the 26.4 installed here changes. Add `boto3`, and `moto` for tests, with exact versions checked when installing. The installed kombu 5.7 accepts redis-py 8.2.1. |
| D12 | **First cleanup in a new environment** | `manage.py cleanup_reports --dry-run` prints how many rows each step would delete, without deleting. |

## 4. Open team questions, and how the code stays neutral

None of these block building step 6. The first two block turning it on in production.

| Team question | How step 6 handles it |
|---|---|
| Event retention period | `EVENT_RETENTION_DAYS`, default 90. Settings refuse anything outside 30 to 730, so a typo can't delete last week's reports |
| Object Lock in compliance mode for 6 years | The writer sends a retention date only when `AUDIT_EXPORT_LOCK_MODE` is set (`COMPLIANCE` or `GOVERNANCE`; default none) |
| Retention for hourly counts and `alert_log` | `HOURLY_COUNT_RETENTION_DAYS` and `ALERT_LOG_RETENTION_DAYS`, default 395 (13 months). Settings refuse anything below 30 for either |
| Spike thresholds and cooldowns | Rows in `alert_rules`, changed on the screens in step 8 |
| Partitioning events | None. Cleanup logs how long it took and whether it finished, so the need would show |
| Redis hosting | `JOBS_BROKER_URL` accepts `redis://` on loopback and `rediss://` elsewhere, through the existing `check_redis_url`, which learns to name the variable it checks. The broker has a Redis database number of its own, or a Redis of its own if hosting needs that. The rate-limit buckets stay alone in theirs |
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

**Queues.** Beat doesn't load the tasks, so it knows nothing that is set on them. Each schedule entry therefore carries its own `queue` and `expires`. Without them, beat would send to the default `celery` queue, which nothing reads.

**A worker refuses to start** unless it reads exactly the queue that matches its database login: `jobs` for `tracker_worker`, `cleanup` for `tracker_cleanup`. A forgotten `-Q` would leave it on Celery's default queue, idle and silent, and a wrong one would fail every job. The check compares names in the settings and opens no connection. Each job still checks its real role (D2).

**Limits.** Each job sets its own statement timeout, not the receiver's 3 seconds. These are starting values.

| Job | Statement | Soft limit | Hard limit |
|---|---|---|---|
| Rollup | 30 s, for one hour of events | 4 min | 4.5 min |
| New issue and regression check | 10 s | 45 s | 55 s |
| Spike check | 30 s | 8 min | 9 min |
| Audit export | 60 s; 5 min for the count of recorded ranges | 30 min | 35 min |
| Cleanup | 30 s a batch | 35 min | 40 min |

Cleanup's soft limit is above its own 30-minute stop, or `incomplete` would never be logged.

**Dead connections.** If a worker's host disappears, Postgres keeps its session, and the job's lock, for about 2 hours by default. Every run in that time would log `skipped`. The jobs' sessions set `tcp_keepalives_idle` to 30 seconds, `_interval` to 10 and `_count` to 3, so Postgres drops them after about a minute. This needs no grant.

**A job killed in the middle of a statement.** Postgres finishes the statement before it notices that the client is gone, so the job's lock would stay held for up to the statement timeout. The jobs' sessions also set `client_connection_check_interval` to 5 seconds, so the lock is free within about that. This needs no grant either.

**Time.** Every job takes `now` as a parameter, which defaults to the database's clock. Tests pass their own, so nothing patches the clock. The database always sets `created_at` itself, and the worker may not. So in a test that runs an alert job more than once, the owner sets `created_at` to the test's `now` after each run.

**Rollup.** Groups `events` by issue for one UTC hour, then inserts with `ON CONFLICT ... DO UPDATE` where the count differs. It uses the `received_at` index. Each hour is its own transaction, **oldest first** from the start hour (D3), because the next run starts one hour before the newest stored hour. Counting an hour again that hasn't changed writes no rows. A run that fails keeps the hours it finished, and the next one carries on from there.

**Cut short.** When the 8-day limit moves the start, some hours are never counted. The run logs `cut_short` as a warning, before it counts anything, but **only if there are events in those hours**: any event after the newest stored hour and before the limit, or, in the newest stored hour or the one before it, more events than the counts show. An outage may have begun halfway through the newest, and a report may have committed just after the last count of the one before. The warning repeats on every run until a newer event is counted, so an alarm must check whether the line appears, not how many there are. A system that was simply quiet for 10 days gives no warning. With no hour stored, it warns if any event is older than the limit.

**Alert check.** For each enabled rule, picks matching issues (D5) with no `alert_log` row for that `window_start`, and inserts `pending` or `suppressed`. The query narrows on `last_seen`, which is indexed and never earlier than `first_seen` or `regressed_at`.

**One report, one email.** An issue can appear, be resolved and come back before any check has seen it. Both rules then match the same report. The new issue alerts, and the regression is stored as `suppressed` (D6). If the new-issue rule is off for that app, the regression alerts.

Both kinds are stored by **one SQL statement**, so both are judged by the same snapshot, and a failure saves neither. Two statements could disagree about a report that commits between them: the second would alert its regression, and the next run would announce the same report as a new issue. Times can't settle this. An alert's `created_at` is when the check's statement started, and `regressed_at` is when the report's transaction started, not when it committed. So an alert dated after `regressed_at` doesn't show that its check saw the return.

**Accepted:** turning the new-issue rule on, within 72 hours of an issue's first report, can announce an issue whose regression has already alerted.

**Spike check.** An issue spikes when its last 60 minutes hold at least `spike_min_count` events, and at least `spike_multiplier` times its baseline.

- **Start point.** The later of `first_seen` and `regressed_at`. The check is skipped until 25 to 26 hours after it (see "Two hours"), so a regressed issue is treated like a new one.
- **Baseline.** The median count for the same UTC hour on up to 7 previous days, using only hours that began at or after the start point. Hours before it are left out, not counted as 0. After it, an hour with no stored count is a real quiet hour and counts as 0.
- **Two hours.** The last 60 minutes usually span two clock hours, so both medians are computed and the **higher** is used. That avoids a false alert when a busy hour begins.
- **Both hours need a past day.** An issue is skipped until **every clock hour in the last 60 minutes has at least one full past day to compare**: until the earlier of the two hours began, yesterday, at or after the start point. That is 25 to 26 hours after it. With only one of the two, a busy hour would be judged by its quiet neighbour alone: an issue that began at 09:01, busy from 09:00 and quiet from 10:00 every day, would alert at 10:05 the next day. **Accepted:** a real spike in that time alerts only once both hours can be compared.
- **Fresh counts.** The spike task runs the rollup first, so hours missed during an outage aren't mistaken for quiet ones. The two jobs start together every 10 minutes, so it **waits up to 60 seconds** for the rollup's lock, and then runs the rollup itself. The wait has its own limit, because the 30-second statement timeout would end it early. If it can't get the lock, it raises no alerts and logs `counts_not_ready`. If the rollup fails, it raises no alerts and logs `failed`. While it waits, it holds one of the `jobs` worker's two processes, so the other jobs may start up to a minute late.

**Cleanup.** In this order, each batch in its own transaction with a 1-second lock timeout and a short pause. While a batch waits it holds the issues it has already locked, so its wait must be shorter than the receiver's 3 seconds:

1. events with `received_at` before the cutoff;
2. issues with `last_seen` before the cutoff and no events;
3. old hourly counts;
4. old alert log rows.

Each batch holds up to 5,000 events, or up to 500 rows of the other tables. It is chosen by a separate query, in ID order, after the last ID of the batch before and up to the highest expired ID, which is read once at the start of each step. The delete then names those IDs **and repeats the cutoff**.

**If a batch times out waiting for a lock, it is rolled back and the run moves on to the IDs after it.** So a run can't loop on one locked row. The run's line counts the skipped batches, and the next day's run tries them again. The same goes for a batch that reaches the statement timeout, because several waits, each short enough, can add up to it.

**The dry run** counts in one read-only transaction. Its hourly counts include those a real run would delete with their issue and so doesn't count, because the role can't read which issue a count belongs to. They differ only for an expired issue that also has counts older than their own retention.

**A step that fails doesn't stop the steps after it**, or one query that fails every day would keep the other tables from ever being cleaned. The run still ends as `failed`, with the first error.

It stops after 30 minutes and logs `incomplete`; the next run carries on. If the receiver is writing to an issue as cleanup deletes it, one waits for the other's row lock. Either `last_seen` has moved and the delete skips it, which works only because the delete repeats the cutoff (Postgres rechecks that condition after the wait, but not the query that chose the batch), or the receiver's insert waits for the delete and then stores the report under a new issue, or, if the issue goes between its insert and its lock, the receiver finds it gone and answers 503, and the catcher's retry stores it. Step 4 built that path (`IssueGone`).

**Audit export.** Up to 50,000 rows per file, repeated until none are left.

1. Take the rows that no recorded range covers, up to the newest row over 1 hour old. Normally these all come after the last exported ID. **A file never crosses a recorded range**: the rows are split at each one, and each part gets files of its own. The newest part goes first. Rows in parts below the last exported ID are late, and are counted in the warning.
2. Build UTF-8 JSON Lines. The first line describes the file: format version, kind (`export` or `repair`), first and last ID, row count, and the checksum of the last file recorded before it. The chain follows the order files were recorded, not the ID order.
3. Write to S3 with its SHA-256. The name holds the UTC time, the range and part of the checksum, so a second try at the same range never meets the first one's name. Overwriting is refused anyway.
4. Insert the `audit_exports` row.

**The run's log line carries the last checksum and ID**: the checksum of the newest recorded file, and the highest audit ID exported so far. It carries them even when there was nothing new to export, and leaves them out only when no file has ever been recorded. Step 10 copies them somewhere outside the bucket. Neither is report data.

Gaps in IDs are normal, since a rolled-back insert uses one up.

**Late rows.** A row is late if its transaction was open for over an hour and committed after higher IDs were exported. There are two cases:

- **Between two recorded ranges.** No range covers it, so step 1 picks it up, in a file of its own.
- **Inside a recorded range.** After the other exports, each run compares the count of **every** recorded range, however old, so a week of failed exports can't hide a late row. At about 5,000 audit rows a day, one such count a day is cheap. The range now holds more rows in the database than its `row_count`. The worker can't tell which row is new, because it can't read S3. It exports **the whole range again except its first row**, which is certain to be in the original file because that file starts with it. The repair's `first_audit_id` is the range's second row. A repair has no row limit: a full file with 2 late rows needs 50,001, and a late row near the end mustn't be cut off.

A range needs a repair only if its count differs **and** no export already starts at its second row. So a repair happens once. If another row turns up later, either the second row has changed, or the repair file's own count is off, and the same rule repairs it.

Checked against step 3, with no migration or new grant:

| Rule in the database | Repair file |
|---|---|
| `first_audit_id` is unique | The second row of a range never started an earlier export, or the repair would already exist |
| `last_audit_id` ≥ `first_audit_id`, `row_count` > 0 | A range with a late row inside it has at least two rows |
| Append-only | The original record is never changed; the repair is a new row |
| Worker grants | Reads `audit_log` and `audit_exports`; inserts exactly the six columns it may |

Each file has its own transaction, so a failed repair can't undo or block a new export. Rows exported twice are identical, since the log is append-only, and a restore matches them by ID.

**A crash between steps 3 and 4** leaves an orphan: a file in S3 with no `audit_exports` row. The next run exports those rows again, so two files name the same previous checksum. If no row was added, both files have the same contents and checksum, so the check tells files apart **by name**. The orphan can't be deleted while locked. The chain check handles it like this:

1. Follow the previous checksums back from the newest recorded file. Those files are the chain, and every link must hold.
2. Any other file is an orphan. It passes, with a note, if its own checksum is right, its previous checksum is on the chain, and every row in it is also in a chain file with the same contents.
3. Otherwise the check fails: a broken link, a missing file, or an orphan holding a row the chain doesn't have or has differently. The one exception is a recorded restore point, below.

If the crash was on the newest file and no run has followed, its rows aren't in the chain yet. The check says "unrecorded, waiting for the next run" and fails until that run happens.

`manage.py verify_audit_exports <folder>` runs this on downloaded files. It is the tool for the scheduled restore test.

- **With the database**, as the readonly role, it checks both ways. Every row in a file must match the database. **Every audit row older than 2 days must be in a chain file**; newer ones are reported as waiting, because the export runs once a day. Every `audit_exports` row must have its file, with the right name and checksum.
- **With `--without-database`**, for a restore years later, it starts from the files that nothing refers to. **It can't tell that the newest files are missing**, and says so. So it always prints the last checksum and last ID, with or without the database, and `--expect-checksum` takes one noted earlier: that file must be in the chain, or be an old file accepted under a restore point, or the check fails.

**Restoring a backup.** If the backup is older than the newest export, the restored database has lost the `audit_exports` rows of the newest files, and perhaps audit rows too. The files stay in S3, locked. The next export links to the newest file the *restored* database knows, so the chain forks there, and new audit rows would reuse the lost IDs. Two commands deal with this.

`manage.py record_restore_point <folder> --expect-checksum <noted checksum>` takes the downloaded files. The admin runs it right after the restore, **before any service starts and before anything else writes an audit row**:

1. It checks that the noted file is in the folder. Without the newest files, the next step would move the ID too little. The option may be left out only if the folder is empty.
2. It moves the audit ID past the highest ID in any file.
3. It writes one audit row, with the admin's own login as the actor: `action` is `restore.point last_id=<that highest ID>`, `object_type` is `audit_export`, and `object_id` is the checksum of the newest file the restored database knows, or `none`.

It refuses if the database already holds a different row under an ID that is in a file: a service started too early, so the restore must be repeated. The row is an ordinary audit row, so it needs no new table, migration or grant for our roles. It is exported like any other, and is still there years later without the database. The admin inserts it by switching to the screens role, and needs the audit owner's rights to move the ID.

`verify_audit_exports` then accepts an **old file**, one that is neither in the chain nor an orphan as above, only if all of this holds:

- its own checksum is right;
- its previous checksum is the one in the restore point, or that of another accepted old file. So every link back to the fork must hold;
- none of its IDs is above the restore point's `last_id`;
- every row in it that is also in the chain or the database is identical there. A reused ID therefore still fails.

The output names each accepted file, and gives **the number of rows that now exist only in S3**. It also lists every restore point with its time and who recorded it, so one that nobody knows about stands out. **Without a recorded restore point, the check fails, as it did before.**

With the database, the restore point is read from `audit_log`, so it counts at once. Without it, it must have been exported first. There are then several files that nothing refers to, so the check tries each as the end of the chain, and keeps the one from which every other file passes. If there is none, it fails.

Rows between the fork and the restore time are in the old files and the database, but not in the new chain until the next export. So the check is run after that export.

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

**Celery settings.** JSON only, no result backend, late acknowledgement off (the next scheduled run repeats the work), soft and hard time limits per job. Both workers and beat start with `celery --quiet -A ...`, or they print a banner straight to stdout. The option goes before the subcommand. The hard limit also ends a job stuck on a hung Postgres server, which the statement timeout can't do.

**The broker's certificate.** Celery's Redis code doesn't verify it unless told to: for a plain `rediss://` URL it logs a warning and turns the check off. So for every `rediss://` broker the settings set `broker_use_ssl` with `ssl_cert_reqs` required and host names checked, for the workers and beat alike. `ssl_` options in the URL itself are refused, except `ssl_ca_certs`, which names the CA file. The settings move it from the URL into `broker_use_ssl`, because what Celery reads from the URL's query wins over that setting. For the same reason the URL may have no other option, and no `;`, after which Celery reads a second broker.

**Beat's schedule file.** Beat writes one, by default in its working folder. In the image that folder belongs to root, and in the end-to-end stack the whole image is read-only. Beat therefore runs with `--schedule` pointing into `/tmp`.

**Killed jobs.** A job that passes its hard limit, or is killed for using too much memory, never reaches its own log line, and its message is already acknowledged. Celery's `task_failure` signal still fires in the worker's parent process. A handler there writes the job's usual `failed` line for `TimeLimitExceeded` and `WorkerLostError`, with `seconds=-` because nobody knows the duration, and ignores every other error, which the job has logged itself. For a passed hard limit Celery fires the signal twice, so the handler writes one line per message ID. If the parent dies too, there is no line, and step 10's alarm for a job with no successful line covers it.

**Celery's other loggers** (worker, pool, beat, connection) go through a filter like the one in `tracker/gunicorn.conf.py`: level and error class stay, the text is withheld. If they were silenced there would be no trace of a fault. If they had no handler, Python would print their tracebacks itself.

**A job beat can't send.** Celery's own line for it would be withheld, name and all. So beat's scheduler writes `job=... status=not_sent error=<class>` in its place. It does this only when the entry's task is one of the five in `jobs/schedule.py`. Beat keeps its entries in a file, so any other name counts as unknown text, and that line stays withheld.

## 6. Phases

In each phase: write the tests and watch them fail; implement; run the tracker suite (coverage at least 80%), the root suite and `ruff`; then commit.

**Phase 0: the plan.** This file is already committed on `plans-5-to-11`. Recheck section 9 and note any differences here. Commit: `docs: recheck step 6 plan against step 5`.

**Phase 1a: shared database helper**
- `describe`, the statement timeout and the role check move from `receiver/store.py` to `config/database.py`. The timeout becomes a parameter. The TCP options move from `config/settings/receiver.py` to a shared settings file. The receiver uses both, unchanged, and `store._cursor` keeps its name, because two test files replace it.
- Tests:
  - all receiver tests still pass untouched;
  - the helper refuses the wrong role, for the worker and for cleanup.
- Commit: `refactor: share the role-checked database cursor and connection limits`.

**Phase 1b: job settings**
- Tests:
  - each new setting refuses bad values, naming the variable and never the value;
  - **29 days is refused and 30 accepted, for each of the three retention settings**;
  - a `rediss://` broker URL always gives a verified connection that uses the URL's CA file, read from the broker connection's own parameters, and one that asks for less is refused (section 5);
  - the three keepalive settings, read back from a job's session over TCP, are the ones in section 5.
- Commit: `feat: add settings for the background jobs`.
- **A separate `fix:` commit, first.** Found in the recheck: `check_redis_url` accepts a `rediss://` URL off loopback that turns the certificate check off (`?ssl_cert_reqs=none`) or the host name check (`?ssl_check_hostname=false`). `RECEIVER_REDIS_URL` has this gap today. The default is safe, because redis-py verifies both unless told not to. You decided on 2026-12-30 to fix it here and not in phase 1a.

**Phase 1c: the key secret leaves the shared settings**
- `KEY_HASH_SECRET` and its check move from `config/settings/base.py` to `receiver.py`. `base.py` still checks `DJANGO_SECRET_KEY`. Whatever makes a key must then use the receiver's settings, such as step 5's one-off key container. That container then needs `RECEIVER_REDIS_URL` as well, which those settings require; nothing connects to it. Step 8's screens read the secret too.
- **If this needs more than a small change, I stop and ask.** Small means those two settings files, `config/checks.py` and the settings of the key container.
- Tests:
  - the jobs' settings and `migrate` load with `KEY_HASH_SECRET` unset, and the receiver refuses to start without it;
  - the receiver still refuses a short secret, a local-only one off loopback, and one equal to `DJANGO_SECRET_KEY`;
  - all receiver and key tests still pass.
- Commit: `refactor: give the key secret only to the services that use it`.

**Phase 2a: Celery app and schedule**
- Add `celery[redis]` (D11), and `--cov=jobs` to `tracker/pytest.ini`. Without it, the 80% gate passes with no job tests at all.
- Tests:
  - every scheduled task exists, takes no arguments, and has the interval and time limits in section 5. Cleanup's soft limit is above 30 minutes, and its hard limit above that;
  - **all five entries, sent through beat's own app to a real Redis with no worker running, land in their expected queues with an expiry, and the `celery` queue stays empty**;
  - cleanup is the only one in the `cleanup` queue;
  - `CELERY_BROKER_URL`, `CELERY_BROKER_READ_URL` and `CELERY_BROKER_WRITE_URL` stop the workers and beat from starting. Celery reads them before its own settings, so any of them would go around the check on `JOBS_BROKER_URL`.
- Check that the coverage report lists `jobs`.
- Commit: `feat: add the Celery app and schedule for background jobs`.

**Phase 2b: logging and locks**
- Tests:
  - a job that raises a database error holding a planted value logs its class and SQLSTATE and not the value, from our logger or Celery's;
  - a warning and a traceback, each with a planted value, sent through each of Celery's own loggers, come out as level and error class only;
  - a second run while the lock is held logs `skipped` and changes nothing.
- Commit: `feat: log fixed lines and stop overlapping job runs`.

**Phase 2c: killed jobs**
- Tests, with a real worker and test-only jobs:
  - **a job that passes a tiny hard limit gives exactly one `failed` line, and so does one whose process gets SIGKILL**;
  - a job that raises an ordinary error also gives exactly one;
  - the worker then runs the next job, and the killed job's lock is free.
- Commit: `feat: log a failed line for a killed job`.

**Phase 3a: hourly rollup**
- Tests, as the worker role:
  - counts are right across an hour boundary, and in a session with another time zone;
  - running twice changes nothing and writes no rows;
  - a late event in the previous hour is picked up;
  - counts older than the start hour are never touched, even after their events are deleted.
- Commit: `feat: roll up events into hourly counts`.

**Phase 3b: catching up**
- Tests, as the worker role:
  - after a 5-hour gap, every missed hour is filled, including the half-counted one;
  - **with 3 days of events and no counts at all, every hour is filled**;
  - **when the third hour fails, the first two stay, and the next run carries on from there**;
  - a 9-day gap with events in it fills the last 8 days and logs `cut_short` once;
  - events left only in the half-counted newest hour also give `cut_short`;
  - **a system with no events for 10 days gives no warning**, and nor does an empty one.
- Commit: `feat: catch up on missed hours one at a time`.

**Phase 4a: default rules**
- Going back drops only the two indexes and leaves the rules. Deleting them would fail once an alert refers to one, and could remove a rule that staff have edited.
- `tests/test_counts_and_alerts.py` deletes the default rules before each of its tests. Otherwise two of its tests fail on the new index, and the ones for bad thresholds pass because of it.
- Tests:
  - the migration adds exactly three rules and doesn't duplicate or overwrite an existing one;
  - it runs forward, back and forward again, **with an alert that refers to a default rule**;
  - a second rule for the same kind, app and environment is refused, with and without an app.
- By hand, once: remove the threshold check, and the threshold tests must fail.
- Commit: `feat: add default alert rules and allow one per scope`.

**Phase 4b: which rule applies**
- A test that really commits empties `alert_rules` afterwards, and Django doesn't put migration rows back. One fixture, for every committing and live test that needs rules, puts the three back with the migration's own SQL and checks that exactly three exist.
- Tests:
  - an app's own rule wins, and a disabled one switches that alert off for that app only;
  - the fixture gives three rules after a committing test, and when they are already there.
- Commit: `feat: pick the alert rule for an app`.

In phases 5 and 6, **every test that expects no alert also has a matching issue that does alert in the same run**. Otherwise it would pass with no rules at all.

**Phase 5a: new issue alerts**
- Tests:
  - a new issue gives one `pending` row; running again gives none;
  - staging, ignored and resolved issues give none;
  - an issue older than 72 hours gives none, **even with its alert log row deleted** (F3);
  - two runs at once, on two connections with the lock bypassed, give one row. **The first insert is held uncommitted until the second is seen waiting for it**, or the two might never overlap.
- Commit: `feat: record alerts for new issues`.

**Phase 5b: regression alerts and the cooldown**
- Tests:
  - a regression alerts; a second within the cooldown is `suppressed`; one after the cooldown alerts;
  - a regression alerted late, after an outage, still gets its full cooldown;
  - a suppressed row doesn't restart the cooldown.
- Commit: `feat: record alerts for regressed issues`.
- Added after the build, for one report, one email:
  - an issue that came back before its first alert gives one `pending` new issue and one `suppressed` regression;
  - **the same when the report's transaction is open as one check starts and commits during it**, with real commits and a second check afterwards;
  - a failure saves neither alert;
  - with the new-issue rule off, or its alert itself suppressed, the regression alerts; so does a later return.
- Commit: `fix: record one alert for one report`.

**Phase 6a: spike thresholds and baseline**
- Tests, each at its boundary:
  - 19 events don't alert and 20 do;
  - just under and exactly 5 times the baseline;
  - one busy day out of 7 doesn't move the median;
  - a busy hour starting at 09:00 doesn't alert at 09:05 (the two-hour baseline);
  - an app's own thresholds are used.
- Commit: `feat: detect spikes against the same hour of the last seven days`.

**Phase 6b: spike start point and cooldown**
- Tests:
  - a quiet day after the start point counts as 0, and a day before it isn't counted at all;
  - **a steady issue 2 days old, at 30 events an hour, doesn't alert**;
  - **a steady issue 2 days after regressing doesn't alert**, though it was quiet while resolved;
  - each of those two does alert when its rate rises to 5 times;
  - an issue is skipped until both clock hours have a full past day: one microsecond too late and exactly in time, at 10:00, 10:20 and just before 11:00, and the same after a regression;
  - a usual busy hour whose past day isn't a full one doesn't alert, and a real spike alerts at the first moment both hours can be compared;
  - **an alert with `created_at` 09:50 and `window_start` 09:00 gives no second alert at 15:10**, and does at 15:51;
  - a spike that starts at 09:50 and lasts 7 hours alerts twice with a 6-hour cooldown.
- Commit: `feat: start spike baselines when an issue appears or comes back`.

**Phase 6c: no spike check on missing counts**
- Tests, with the rollup's lock held on a second connection and hours missing for a steady issue:
  - **held past the limit: no alert, and `counts_not_ready`** (the limit is a parameter, so the test is quick; the default is checked to be 60 seconds);
  - **released during the wait: the hours are filled and the check runs**, with no false alert for the steady issue and one for a real spike;
  - when the rollup fails: no alert, and `failed`;
  - 3 days of steady events and no counts at all: every hour is filled, and no alert for the steady issue.
- Commit: `feat: check for spikes only on complete counts`.

**Phase 7a: retention cleanup**
- Tests, as the cleanup role:
  - rows just inside each cutoff stay and rows just outside go;
  - an issue with one remaining event stays;
  - its hourly counts go with it, and its alert log rows stay, without an issue;
  - `audit_log`, `audit_exports`, `apps` (with all three counters) and `app_keys` are identical before and after;
  - deleting works across several batches, and stops at the time limit with `incomplete`.
- Commit: `feat: delete expired reports in batches as the cleanup role`.

**Phase 7b: locked issues and the dry run**
- Tests, as the cleanup role, on two real connections:
  - **an expired issue comes back while cleanup waits for it:** the receiver's lock is held first, and cleanup is seen waiting. After the commit the run succeeds, that issue and its new event stay, and the other expired issues in the batch go;
  - **one issue among several expired ones stays locked past the timeout**, with small batches: the run ends, counts one skipped batch, and deletes every other batch, before and after it. Once the lock is gone, the next run deletes the rest;
  - a receiver write that loses the race gets `IssueGone`, and its retry is stored;
  - the dry run deletes nothing and its numbers match the real run, **including an issue whose events have all expired but are still there**. It counts expired issues with no event newer than the cutoff.
- Commit: `feat: skip locked batches and add a cleanup dry run`.

**Phase 8a: audit export files**
- Tests, as the worker role, with an in-memory store:
  - the file holds exactly the expected rows, and the checksum matches;
  - rows under 1 hour old are left for next time;
  - each file links to the previous checksum, and the first has none;
  - ID gaps are fine; an empty log makes no file;
  - a failed write leaves no `audit_exports` row, and the next run exports the same rows;
  - **the log line's checksum and ID are those of the newest recorded file and the highest exported ID**, also on a run with nothing new. With no file ever recorded, it has neither.
- Commit: `feat: build chained audit export files`.

The tests in 8b and 8c run as the worker role, in a scratch database with real commits, since audit rows can't be deleted afterwards. One connection holds its insert open while higher IDs are exported, then commits. **At the end of each, every audit row over 1 hour old must be in at least one file.**

**Phase 8b: late rows between ranges**
- Tests:
  - **ranges 1-40 and 60-100 are recorded, row 50 commits late, and rows 101-120 are new: one file holds exactly 50-50, another 101-120, and the warning says 1**;
  - new rows are exported in the same run, before the late ones;
  - the warning gives the number of late rows and nothing else.
- Commit: `feat: export audit rows that commit late`.

**Phase 8c: repairs inside a range**
- Tests:
  - **a late row inside a range ends up in a repair file**, including row 110, late inside the 101-120 range that 8b's case leaves;
  - **exports fail until 9 days after the late row's range was recorded: the row is still exported**;
  - new rows are exported first, and if the repair's write fails, the new export still stands and the next run repairs;
  - running again makes no second repair;
  - a second late row in the same range is repaired too, both before and after the first repair's starting row;
  - several late rows in one range need one repair;
  - a full file (with a small row limit) and two late rows give one repair that goes past the limit.
- Commit: `feat: repair exported ranges that gained a row`.

**Phase 8d: S3 writer**
- Tests, with `moto`:
  - the object, its checksum and, when set, its lock mode and 6-year date;
  - an existing name isn't overwritten, and a retry of the same range gets a new name;
  - no bucket set gives `disabled`;
  - an S3 error is logged as its class only.
- Commit: `feat: write audit exports to S3`.

**Phase 8e: chain check**
- Tests, each with and without the database where both apply:
  - it accepts a good chain, including one with repair files, and always prints the last checksum and last ID;
  - **an audit row that no file holds: reported as waiting now, and a failure with `now` 3 days later.** The test moves `now`, because a trigger sets `occurred_at` and an old row can't be inserted;
  - **the newest file is deleted: it fails with the database, and with `--expect-checksum`.** With neither, it passes and says it can't tell;
  - a file under the wrong name, or with the wrong checksum, fails;
  - it fails for an orphan with an extra or changed row, for a broken link, and for a missing middle file.
- Commit: `feat: verify the audit export chain`.

**Phase 8f: orphans in the chain check**
- Tests:
  - **a crash after the S3 write** (the insert is made to fail) leaves two files with the same previous checksum: the check passes and names the orphan;
  - the same when no row was added, so both files are identical: the orphan is still named;
  - an orphan with no later run is reported as waiting;
  - no output of the command, in 8e or here, holds row contents.
- Commit: `feat: recognise orphan files in the export chain`.

The tests in 8g to 8i need a real restore. The scratch database is copied (`CREATE DATABASE ... TEMPLATE`), which stands in for the backup. More rows are added and exported in the original. The copy, whose IDs are back where they were, then plays the restored database, and all the files are kept.

**Phase 8g: record a restore point**
- Tests:
  - **after a restore to before the newest export, the next audit row gets an ID above every ID in the files**, and so does the restore point's own row;
  - the row holds the right checksum and ID and the admin's name, and fits its columns. With no export in the backup, it says `none`;
  - it refuses, and writes no row, when the noted file isn't in the folder, and when an ID was already reused;
  - none of the tracker's own logins can run it.
- Commit: `feat: record a restore point in the audit log`.

**Phase 8h: accept a recorded restore point**
- Tests, with the database, after a restore to **before the newest two exports** and one new export:
  - **without a restore point, the check fails, as before**;
  - **with one, it passes, names both old files, and counts exactly the rows that exist only in S3**. Rows also in the backup aren't counted;
  - a crash orphan made before the restore passes too;
  - it fails when an old file has a changed row, a wrong checksum or a missing link, or an ID above the restore point's;
  - it fails when a new row reused an old ID;
  - `--expect-checksum` with a checksum noted before the restore passes, and fails if that file is gone;
  - a restore to *after* the newest export passes, with no old files and a count of 0.
- Commit: `feat: accept audit files from before a recorded restore`.

**Phase 8i: restore points without the database**
- Tests, with `--without-database`:
  - 8h's good case passes with the same names and count, and fails without the restore point;
  - it fails while the restore point isn't in any file yet, and passes after the next export;
  - **two restores, the second to before the first**, pass with both restore points, with and without the database;
  - no output of either command holds row contents, apart from a restore point's time and who recorded it.
- Commit: `feat: verify a restored export chain without the database`.

**Phase 9a1: live run from the schedule**
- Real beat and worker processes, on the local Redis (database 14, checked as step 4 checks 15), with real logins. A test-only module takes the real schedule entries and changes nothing but their intervals, to a few seconds. So beat, the queues and the expiry are the real ones, and cleanup and the export run from the schedule too.
- Tests:
  - stored events become counts and a `pending` alert, with no task sent by hand;
  - every one of the five jobs writes a successful line, or `disabled` for the export without a bucket;
  - beat starts from the real schedule with only the broker URL set, and no database password or secret;
  - both workers and beat exit cleanly on SIGTERM.
- Commit: `test: run the jobs live from the schedule`.

**Phase 9a2: roles, logs and messages in the live run**
- Tests:
  - the `jobs` worker can't delete an event, and the `cleanup` worker can't read the audit log;
  - the logs of both workers and beat hold only fixed lines, start-up included, after a run over events made from the fake-PHI fixtures;
  - broker messages hold only a task name and Celery's own fields.
- Commit: `test: check the live jobs' roles, logs and messages`.

**Phase 9b1: in the end-to-end stack**
- Add `jobs`, `cleanup` and `beat` to `e2e/compose.yaml`, on the tracker's network only. The broker is the tracker's Redis with a different database number, so step 5's "nothing but buckets" check stays as it is, for the rate-limit database only.
- `e2e/postgres/02-e2e-roles.sql` takes the worker's and cleanup's passwords away. Each gets one made for the run, listed in `SECRET_NAMES` in `e2e/stack.py` so that the scan looks for it too.
- **The scan stops with an error if the tracker's Redis uses any database but 0**, and it runs at the end of every end-to-end run. So reading the broker's database comes in this phase, not in 9b2. The "nothing but buckets" check then looks at database 0 only.
- Three lists name the containers by hand and need the new ones: `LONG_RUNNING` in `test_clean_scan.py` and in `test_planted.py`, and the values planted in each log. A container with an empty log also stops the scan, so each new one must log at least one line when it starts.
- The sample app uses `development` keys, and the default rules cover production only. So the end-to-end harness adds one more rule: new issues, `development`, all apps. It inserts it as the screens role after migrating, over the admin's connection, because this stack's migration role can't become screens. **It exists only in this stack, never in the default rules or a migration.** Step 7 reuses it.
- Tests:
  - **the built image imports `kombu.transport.redis`**, which the local suites can't prove (D11);
  - before the harness adds its rule, the database holds exactly the three default rules, all for production;
  - an error raised in the sample app becomes an hourly count and a `pending` alert, within 6 minutes on the real schedule;
  - the broker works over TLS.
- Commit: `test: run the jobs in the end-to-end stack`.

**Phase 9b2: the scan covers the jobs**
- `e2e/places.py` already reads Redis lists, sets and sorted sets, and from 9b1 both of the tracker's Redis databases. It reads the files in `/tmp` and `/dev/shm` of the receiver and sample containers only, so the three new containers are added (`FILE_SERVICES`). Beat's schedule file is there.
- Workers take messages at once and Redis deletes empty lists, so the queues are normally empty. Only Celery's own keys about its queues stay. The test stops both workers and sends every schedule entry first.
- Tests:
  - **each of the two queues holds at least one message when it is scanned**, and the scan finds nothing there or in the three new containers' logs;
  - **a value planted in a queued message is found**, and so is one in a set and one in a sorted set, each with its own value. They are then deleted and no longer found;
  - a value planted in each new container's log is found.
- Commit: `test: scan the job queues and logs for fake PHI`.

**Phase 9c: docs**
- A jobs section in `tracker/README.md` (running them, settings, late rows, orphans, the chain check, the two commands after a restore), the section 7 changes, and notes from the build here.
- `e2e/README.md` is corrected. Step 5 wrote that nothing fills `alert_rules`, `alert_log`, `issue_hourly_counts`, `audit_log` or `audit_exports`. The first three now have rows, so the scan is evidence about them. The two audit tables are still empty. It also says that the scan now reads the job queues, and no longer says that background jobs don't exist.
- Commit: `docs: document the step 6 jobs`.

If a phase needs a new grant, I stop and ask. I don't expect one: every statement above fits the existing map.

## 7. Changes to `system-design.md`

Listed here only. They are made in phase 9c, once you approve.

| Section | Change |
|---|---|
| 1 and 7 | The broker has its own Redis database number, or its own Redis. `KEY_HASH_SECRET` goes only to the receiver and the screens |
| 1 and 7 | The Celery worker becomes two services, `jobs` and `cleanup`. Beat stays its own service with exactly 1 task, stopped before its replacement starts, with no database access: its arrow goes only to Redis (D2) |
| 3, connection budget | Replaced by the table in section 5: 73 steady and 140 with everything deploying, not about 40. `max_connections` of 200 and one service deployed at a time go to step 10 |
| 4, schedules | The rollup catches up after an outage, up to 8 days (D3). The spike check waits for it (section 5). Exports wait 1 hour, and late rows get files of their own (D9) |
| 4, spike rule | The baseline uses only days since the issue was first seen or last regressed; "days with no events count as 0" applies only after that. The 24-hour skip becomes 25 to 26 hours, until both hours have a past day, and also follows a regression. The baseline is the higher of the two hours the window spans |
| 2, audit log outside the database | How the chain check treats orphan and repair files, and that every row older than 2 days must be in a file. How a restore is recorded, and which old files are then accepted |
| 4, cooldown | It runs from the last unsuppressed alert's `created_at` (D6). Alerts look back 72 hours (D5). The global cap of 30 an hour belongs to sending, so it is in step 7 |
| 2, `alert_rules` | One rule per scope, and three default rows (D4) |
| 2, `issues` | `event_count` is a lifetime count (F6) |

## 8. Risks

| Risk | Mitigation |
|---|---|
| Cleanup deletes too much, and it can't be undone | A 30-day minimum for every retention setting, a dry run, boundary tests, a role that can't reach the audit tables, and backups (step 10) |
| Moving receiver code in phases 1a and 1c breaks it | A pure move, with every step 4 test unchanged |
| A flood of alerts on first start | The 72-hour look-back, plus step 7's global cap |
| A deploy runs out of database connections, so reports get 503 | The budget above, `max_connections` of 200 and one service at a time (step 10) |
| A late audit row is missed | Every recorded range is counted again each day, however old. The restore test fails for any row older than 2 days that is in no file |
| A restored backup breaks the audit chain for 6 years, because the files can't be deleted | The restore point (phases 8g to 8i). It must be recorded before any service starts, so it comes first in step 9's restore runbook |
| Someone records a false restore point to hide lost rows | It is an audit row itself. The check lists every one, and names and counts what it accepted |
| False spikes after an outage | No spike check without complete counts (phase 6c) |
| A job is always `skipped`, because a lost worker's session still holds its lock | Keepalives end the session in about a minute. Step 10 alarms when a job has had no **successful** line for a set number of intervals |
| One locked row stops cleanup, or keeps it looping | The batch is skipped by ID and counted |
| The audit export silently stops | A `disabled` or `failed` line on every run, alarmed on in step 10 |
| Object Lock is switched on by mistake and can't be undone | Off by default. Turning it on needs compliance's approval |
| Beat loses its schedule file on restart and skips a daily run | Both daily jobs catch up on their next run |
| High volume (1 million deletes a day) outruns cleanup | The `incomplete` line shows it. Partitioning remains the answer, as the hosting document says |

## 9. Assumes from step 5

Rechecked on 2026-12-30 against the code of the finished step 5 (`2b1498d`). No decision in section 3 changes. "Corrected" marks what the plan had wrong; the phases above are updated to match.

- `docker/receiver/Dockerfile` exists, so the workers can use the same image with another command. **Corrected:** it doesn't hold all of `tracker/`. `.dockerignore` lets in only the source folders, and leaves out `tracker/tests`, `tracker/conftest.py` and every `.sql`, `.env`, `.key`, `.pem` and `.dump` file. `tracker/jobs/` gets in without a change, but SQL kept in a `.sql` file wouldn't.
- The image's gunicorn options (`--bind`, `--no-control-socket`) are part of its default command, which the workers and beat replace whole. They change nothing in `gunicorn.conf.py`, so F9's 8 connections a task still holds.
- `e2e/compose.yaml` runs Redis over TLS. Celery needs its own TLS settings for that (`broker_use_ssl` with the CA file), which the receiver's client didn't. **Corrected:** without them Celery connects anyway, unverified (section 5).
- The e2e scan finds containers and tables by itself. **Corrected:** three hand-written lists must name each new container too (phase 9b1). The new tables' names are already listed.
- **Corrected:** the scan already reads every Redis type the broker uses, in `e2e/places.py`. What it lacks is any database but 0, which it refuses.
- **Corrected:** the "nothing but buckets" check covers everything the scan reads from Redis, so it must be limited to the rate-limit database once the scan reads two (phase 9b1).
- After every test it checks the receiver's log, `sample-app`'s counters and, since phase 5a, both sample apps' logs. The tests in 9b1 and 9b2 run under that check too. It doesn't read the logs of the jobs' containers.
- Before the stack is removed, that check runs once more after the receiver's log has gone quiet, and then the whole fake-PHI scan does. So everything the jobs log, store or queue in 9b1 is scanned then.
- Its Postgres runs with `log_min_error_statement = panic` and `log_error_verbosity = terse`, so a job's failed statement doesn't reach Postgres's log.
- Its one-off key container runs `create_key` under `config.settings.base`, so it needs the receiver's settings after phase 1c, and with them `RECEIVER_REDIS_URL`.
- `e2e/README.md` lists five tables nothing writes to: `audit_log`, `audit_exports`, `alert_log`, `alert_rules` and `issue_hourly_counts`. That matches phase 9c.
- The 100 ms Redis timeout held up under TLS, unchanged.
- Step 5 changed no code in `tracker/`, so `receiver/store.py`, which phase 1a moves code out of, is as step 4 left it.
- Step 5 left contract behaviour unchanged, apart from the README sentence in C4. The catcher now logs reports lost at shutdown, which nothing here depends on.

## 10. Verification

```
docker compose up -d --wait postgres redis
uv pip install --python .venv/bin/python -r requirements-dev.txt
.venv/bin/pytest                               # contract + catcher, unchanged
(cd tracker && ../.venv/bin/pytest)            # includes the live jobs; coverage >= 80%
(cd tracker && ../.venv/bin/python manage.py makemigrations --check --dry-run)
(cd e2e && ../.venv/bin/pytest)
(cd tracker && ../.venv/bin/ruff check . ../e2e)
```

By hand: start the receiver, both workers and beat. Post a report, and see its hourly count and `pending` alert. Run the cleanup dry run.

Done when:

- all three suites pass three times in a row;
- coverage is at least 80%, with `jobs` in the report;
- migrations run forward and back, and the privilege map test passes unchanged;
- phases 0 to 9c are local commits on `step-6-jobs`, with nothing pushed.
