# Step 7: email alerts

Branch `step-7-email`, from `main` once step 6 is merged. I'll check the branch and HEAD before each commit. Tests come first in every phase (RED, then GREEN), with one commit per phase and each phase under 20 minutes. If a phase runs over, I commit the part that passes and split the rest. Nothing is pushed. **After each phase I stop with a 3-line summary (what was built, test count, anything open) and wait for you.**

I planned this myself, without subagents. I checked it against `CLAUDE.md`, `docs/build-plan.md`, `docs/design/system-design.md` (sections 2, 4, 6 and 9), the step 5 and 6 plans, the code in `tracker/`, and the installed Django 5.2.20 mail backend and Python `smtplib`. Steps 5 and 6 aren't built yet, so section 9 lists what to recheck.

## 1. Context

Step 6 decides which issues deserve an alert and stores each one in `alert_log` as `pending`. Step 7 emails them to the one shared inbox.

When this step is done:

- a `pending` alert is emailed within about a minute;
- **no alert is ever emailed twice**, even after a crash, a lost connection, a database failure or two runs at once;
- an alert that may not have arrived is visible, never silently lost;
- an email holds only the app and a link, plus the error type if compliance approves it;
- at most 30 emails an hour reach the inbox, and a burst of spikes can't use up a new issue's only alert;
- no address, mail server text or stored value is logged.

## 2. What the code changes about the design

| # | Found | Effect here |
|---|---|---|
| F1 | SMTP can't promise "exactly once". If the connection drops after the message is sent but before the server's answer, nobody can tell whether it was accepted. | We must choose between a possible double and a possible miss (D1). |
| F2 | The system design has the alert jobs queue one Celery message per email, with Celery retries. Step 6 has no retries, no message arguments, and relies on the next scheduled run. | Sending becomes a sixth scheduled job that reads `pending` rows. `alert_log` is the queue (D2). |
| F3 | `alert_log.status` allows only `pending`, `sent`, `failed` and `suppressed`. There is no "sending". | Not needed. A row is marked `failed` before the send and `sent` after it (section 5). No migration. |
| F4 | The worker role may already update `status`, `attempts` and `sent_at`, and read `issues.error_type`, `issues.status` and `apps.name`. | No new grant. |
| F5 | Called the usual way, Django's mail backend connects, sends and closes in one call. A dropped connection then raises the same error whether or not the email went out. | We call `open()`, `send_messages()` and `close()` separately, so each failure has one meaning. |
| F6 | `smtplib` errors contain the server's reply and the email addresses. | Logs hold the error's class and numeric code only. |
| F7 | `CLAUDE.md` allows only app, error type and a link. The system design also wants the alert kind in the subject, if compliance agrees. | `CLAUDE.md` wins: the kind is off by default (D4). |
| F8 | By default Django builds `Message-ID` from the machine's host name. | We set our own, so no internal name leaves. |
| F9 | Step 5's sample app must use `development` keys, and step 6's default rules cover production only. | **Step 6's phase 9b test ("an error in the sample app becomes a `pending` alert") can't pass without a `development` rule.** Step 6's phase 9b now adds one, in the end-to-end stack only. Phase 6 here reuses it. |

## 3. Decisions I need from you

**Approved**, with the error type off by default (D4), and new issues first at the cap (D5, changed after the step 6 review).

| # | Decision | Recommendation |
|---|---|---|
| D1 | **Possible double or possible miss** | **Never send twice.** If we can't tell whether an email went out, we don't resend. The cost: a crash or dropped connection at the wrong moment can lose one email. For a new issue that is its only one. The row shows as `failed`, the log counts it, and the issue is still on the screens. |
| D2 | **How sending starts** | A scheduled job, `send_alerts`, every minute on the `jobs` queue, as `tracker_worker`. No message per alert, so nothing is lost if Redis is. |
| D3 | **Retries** | Only when the email certainly didn't go out. If the mail server can't be reached, the alert stays `pending` and costs no attempt. If the server refuses it, up to 8 attempts, spread over 23 hours from when the alert was raised. After 24 hours a `pending` alert becomes `failed`, because old news isn't worth sending. |
| D4 | **Content** | Subject: `Error alert: <app>`. Body: app and link only. **The error type is off by default until compliance approves it**, because a class name can hold a patient's name. If it is turned on, it goes in the body and never the subject, because mail systems log subjects and phones show them on lock screens. The app is its contract name, not the free-text display name. |
| D5 | **Over the hourly cap** | At most 30 emails in 60 minutes. **New issues are always sent first.** Over the cap, a new-issue alert stays `pending` and waits for a free slot, up to D3's 24-hour limit, because it is the only one that issue ever gets. A regression or spike becomes `suppressed` and is never emailed. The log line counts both, so step 10 can raise an alarm. |
| D6 | **Issue no longer unresolved** | If it was resolved or ignored before the email went, the alert becomes `suppressed`. |
| D7 | **Mail service** | Plain SMTP through Django's own backend, so Amazon SES or an Omni relay both fit. No mail library or provider SDK. |
| D8 | **New pin** | `aiosmtpd`, development only, as the tests' real SMTP server. Exact version checked when installing. |

## 4. Open team questions, and how the code stays neutral

None of these block building. The first two block turning email on in production.

| Team question | How step 7 handles it |
|---|---|
| Mail service, and whether the BAA covers it | SMTP settings. With no `ALERT_EMAIL_HOST`, the job logs `disabled` and changes nothing |
| Inbox address | `ALERT_EMAIL_TO`: exactly one address |
| Show `error_type`? | `ALERT_EMAIL_SHOW_ERROR_TYPE`, **default false until compliance approves it**. The email then holds the app and link only. When true, the body also holds the error type. The build plan would add the environment, which `CLAUDE.md` doesn't allow today, so that needs your change there first |
| Alert kind in the subject | `ALERT_EMAIL_SHOW_KIND`, default false until compliance agrees |
| Hourly cap | `ALERT_EMAIL_HOURLY_CAP`, default 30, from 1 to 500 |
| Address of the screens | `SCREENS_BASE_URL`. HTTPS unless on loopback, with no user name, path, query or fragment. A single `/` at the end is accepted and dropped. The screens are served from `/`, so a path would break every link |

## 5. Design

**Files.** `jobs/send_alerts.py` holds the job and its SQL, and `jobs/alert_email.py` builds the message and talks to the mail server. There is one new thin task in `jobs/tasks.py` and one entry in `jobs/schedule.py`. **The entry carries its own queue (`jobs`) and expiry (1 minute)**, like step 6's: beat doesn't load the tasks, so without them it would send to a queue that nothing reads. Settings join `config/settings/jobs.py`, with checks in `config/checks.py`.

**One run**

1. Take step 6's advisory lock. If it's held, log `skipped`.
2. Mark `pending` alerts older than 24 hours as `failed`.
3. Pick the next alert that is due: **new issues first**, then regressions and spikes, oldest first within each. If there is none, stop without contacting the mail server.
4. If its issue is gone or no longer unresolved, mark it `suppressed` and go to 3.
5. If the cap is reached, mark every due regression and spike alert `suppressed`, leave the new-issue alerts `pending`, and stop.
6. **Open** the mail connection. If that fails, stop. Nothing has changed.
7. **Claim** the alert in its own committed transaction.
8. **Send**, outside any transaction.
9. **Record** the result, then close the connection. An error while closing is logged and never changes the result.
10. Go to 3. Stop after any failure, or once 20 seconds have passed.

Each email uses its own connection. At 30 an hour that costs nothing, and an idle connection can't die between two emails.

**The claim** is what prevents doubles:

```sql
UPDATE alert_log SET status = 'failed', attempts = attempts + 1, sent_at = now()
 WHERE id = %s AND status = 'pending'
RETURNING attempts
```

Only one run can move a row out of `pending`, and only `pending` rows are sent. The row says `failed` until we know better, so a process that dies at any point after this leaves a row nobody will send again. No clean-up job is needed.

| What happened | `status` | `sent_at` | Sent again? |
|---|---|---|---|
| Mail server unreachable, TLS or login failed (before the claim) | `pending` | empty | Yes, next run |
| Server accepted it | `sent` | set | No |
| Server refused it (a 4xx or 5xx answer), attempts left | `pending` | empty | Yes, when due |
| New issue, over the hourly cap | `pending` | empty | Yes, when a slot is free |
| Regression or spike, over the hourly cap | `suppressed` | empty | No. Certainly not sent |
| Refused for the 8th time, or over 24 hours old | `failed` | empty | No. Certainly not sent |
| Connection lost during the send, or an answer that isn't 4xx or 5xx | `failed` | set | No. **May have been sent** |
| Worker killed after the claim | `failed` | set | No. May have been sent |
| Accepted, but the database failed before the result was recorded | `failed` | set | No. Was sent |

So `failed` with a `sent_at` means "may have been sent". Step 8 must label it that way.

**When a refused alert is due again.** After `created_at` plus 5 minutes, 15 minutes, 1, 3, 6, 12 and 23 hours, for attempts 2 to 8. This needs no new column. 5xx answers are retried too: every alert has the same sender and recipient, so a 5xx is almost always a wrong setting that someone will fix, not a bad message.

**The cap** counts rows whose `sent_at` is in the last 60 minutes. That includes "may have been sent", so it never undercounts. The query also narrows on `created_at`, which is indexed. A waiting new-issue alert costs no attempt. More than 30 new issues an hour, kept up for a day, would still make some of them `failed` at 24 hours; they count as expired in the log line.

**The email**

```
Subject: Error alert: sample-app

App: sample-app
https://tracker.example.test/issues/123/
```

With `ALERT_EMAIL_SHOW_ERROR_TYPE=true`, a line such as `Error type: records.lookup.RecordNotFound` comes after the app.

- Plain text only: no HTML, images or tracking.
- The link holds only the issue's ID, and the page needs sign-in. Step 8 must serve `/issues/<id>/`.
- `Message-ID` is `<alert-ID@sender's domain>`, the same on every attempt. Some mail systems use it to drop doubles, but nothing here relies on that. `Auto-Submitted: auto-generated` stops out-of-office replies.

**TLS.** STARTTLS or implicit TLS is required unless the mail server is on loopback. Django checks the certificate against the system's trusted CAs.

**Settings.** `ALERT_EMAIL_HOST`, `_PORT`, `_USER`, `_PASSWORD`, `_SECURITY` (`starttls` or `tls`; `none` on loopback only), `_FROM` and `_TO`, plus those in section 4. If the host is set, the rest must be complete, and user and password come together or not at all. Only the `jobs` service gets them. The `cleanup` worker and beat start without them.

**Time limits.** 10 seconds for each SMTP exchange, a soft limit of 150 seconds and a hard limit of 180. A stuck mail server holds one of the `jobs` worker's two processes, so the other jobs keep running.

**Logging.** One fixed line per run, as in step 6: job, status, duration, and counts of sent, refused, unknown, suppressed, waiting for the cap, and expired. It also gives:

- `unknown_24h`: rows in the last 24 hours that may not have arrived. It is how a lost email shows after the whole worker is killed;
- the age of the oldest `pending` alert.

If only the job's process is killed, or it passes its hard limit, step 6's handler in the worker's parent process writes the `failed` line for `send_alerts`, as for any other job.

A mail failure adds only its class and code, such as `SMTPDataError code=554`.

## 6. Skill advice: used and rejected

All three skills are installed. `hipaa-compliance` is a short entry point that defers to `healthcare-phi-compliance`, so I read that too. They are advice only: `CLAUDE.md`, the system design and the step 6 plan win.

**django-celery**

| Advice | Verdict |
|---|---|
| Claim ownership before external I/O, then record the result | **Used.** It is the core of section 5 |
| Guard updates with the expected status | **Used**, in the claim |
| Eager mode proves nothing about retries, acknowledgement or crashes; test with a real broker | **Used.** Phase 5 runs real processes. `CELERY_TASK_ALWAYS_EAGER` isn't set anywhere |
| Soft and hard time limits; a lock against overlapping runs; one beat | **Used**, already in step 6 |
| `autoretry_for`, `retry_backoff`, `self.retry` | **Rejected.** They retry on an error's class, and a lost connection looks the same before and after the server accepted the email. A retry would send some alerts twice |
| `acks_late`, `task_reject_on_worker_lost` | **Rejected.** They run a task again after a crash, which is when we can't know whether the email went. The claim would block a double anyway, so they would add nothing: the next scheduled run already picks up what is safe to send |
| The payment example's `acks_late` plus an idempotency key | **Rejected.** It is safe only because the payment provider drops repeats by key. SMTP has no such key |
| `delay_on_commit` and a transactional outbox | **Not needed.** Nothing is published per alert, and `alert_log` already is the outbox |
| `django-celery-results`, `django-celery-beat`, result settings | **Rejected.** Step 6 has no result backend, and beat has no database access |
| Log IDs and arguments, a `task_failure` hook to Sentry, Flower | **Rejected.** Fixed log lines only, and no Sentry. Step 6 does use the signal itself, to log a killed job |
| Re-raise after recording a failure so Celery sees it | **Rejected.** There is no result backend, and Celery's own failure lines are kept without their text. Our log line is the record |

**hipaa-compliance** (with healthcare-phi-compliance)

| Advice | Verdict |
|---|---|
| Vendors are blocked until their BAA status is clear | **Used.** Email is off until a mail server is set, and that waits for IT and compliance |
| Minimum necessary | **Used.** Two facts in the body by default, only the app in the subject |
| No PHI in logs, URLs or error text; opaque IDs in links | **Used** |
| Random UUIDs rather than plain IDs in URLs | **Rejected.** The issue ID isn't about a patient, and sign-in protects the page, not a secret link |
| Audit every read and write | **Not here.** No person views anything in this step. `alert_log` records what was sent, and step 8 audits the page the link opens |
| Row-level security | **Rejected.** Column grants per role already limit each service |
| Escalate to `healthcare-reviewer` | **Left to you.** I don't start subagents unasked. Step 9 has the compliance review |

**error-handling**

| Advice | Verdict |
|---|---|
| Never swallow an error; every `except` handles, re-raises or logs | **Used** |
| Retry only what is safe to retry | **Used, but stricter:** the test is "certainly not sent", not "temporary" |
| Don't retry permanent (4xx HTTP) errors | **Changed.** SMTP's equivalent is 5xx, and here that means a wrong setting, so it gets the same limited retries |
| Retry in a loop with backoff inside the process | **Rejected.** It would hold a worker while sleeping. The delay comes from `created_at` and the schedule |
| Log full error context on the server | **Rejected.** It would log addresses and mail server text |
| `AppError` hierarchy, status codes, JSON envelope, user messages | **Not relevant.** This job has no API or user. Three outcomes (accepted, refused, unknown) are enough |

## 7. Phases

In each phase: write the tests and watch them fail; implement; run the tracker suite (coverage at least 80%), the root suite and `ruff`; then commit. Every test that commits or runs live, and needs alert rules, uses step 6's rules fixture. Without it the rules may be gone, and a "no email" test would pass for the wrong reason.

**Phase 0: the plan.** Recheck section 9 and note any differences here. Commit: `docs: recheck step 7 plan against step 6`.

**Phase 1: settings**
- Tests:
  - no host means disabled, and the `cleanup` settings and beat still load;
  - with `ALERT_EMAIL_SHOW_ERROR_TYPE` unset, the error type is off; anything but `true` or `false` is refused;
  - each bad value is refused, naming the variable and never the value: a partial setup, two recipients, a line break in an address, no TLS off loopback, a plain HTTP base URL off loopback, a base URL with a path (`https://host/tracker`), a cap of 0. A base URL ending in a single `/` gives the same link as one without.
- Commit: `feat: add settings for alert email`.

**Phase 2: the message**
- Tests, with Django's test email backend:
  - subject, body and headers match exactly, for both values of each of the two switches;
  - **by default the error type appears nowhere, headers included; when on, it appears once, in the body only;**
  - the kind, environment, route, task, frames, counts and display name never appear, checked with an issue where each has a planted value;
  - the link holds only the base URL and the issue ID;
  - `Message-ID` is the same on a second attempt and holds no host name;
  - every `fake_phi/receiver` fixture that is stored gives a clean email, for both values of the error type switch. The known gap (a name inside a class name) is its own test: it doesn't appear by default, and does with the error type on.
- Commit: `feat: build the alert email`.

**Phase 3: talking to the mail server**
- Tests, against a real local `aiosmtpd` server:
  - accepted;
  - refused at the sender, the recipient and the message, with 4xx and 5xx;
  - **connection dropped after the message but before the answer gives "unknown"**, and so does a timeout there;
  - unreachable, wrong certificate, no STARTTLS and wrong password all fail at `open()`, and the server receives no message;
  - an error while closing doesn't change "accepted";
  - no description holds an address or the server's text.
- Commit: `feat: send alert email with a clear outcome for each failure`.

**Phase 4a: claim, send, record**
- Tests, as the worker role, one for each row of the table in section 5, plus:
  - the claim is committed before the server sees the message (checked from a second connection while the server holds its answer);
  - **two runs at once, on two connections with the lock bypassed, send one email**;
  - no transaction is open during the send;
  - an outage costs no attempts;
  - a database failure after acceptance never leads to a second email;
  - each retry time, just before and just after it; the 8th refusal; just under and over 24 hours.
- Commit: `feat: send pending alerts at most once`.

**Phase 4b: the cap, new issues first**
- Tests:
  - **a burst of 40 spikes, all older than one new issue: the new issue is the first email**, then 29 spikes, and 11 spikes are `suppressed`;
  - the cap is already used up when a new issue arrives: it stays `pending` with no attempt used, a due regression and a due spike become `suppressed`, and **the new issue is emailed once the oldest email is over 60 minutes old**, ahead of a spike that came later;
  - a new issue still waiting just under 24 hours is sent when a slot frees; just over, it is `failed` with no `sent_at`;
  - for regressions and spikes alone, the 30th email goes and the 31st is `suppressed`;
  - rows that may have been sent count towards the cap, and refused ones don't.
- Commit: `feat: cap alert email and send new issues first`.

**Phase 4c: changed issues and log line**
- Tests:
  - a resolved, ignored or deleted issue gives no email;
  - one issue can't flood the inbox: step 6's cooldown and this job together, with a controlled clock (the owner sets `created_at` after each run, as in step 6);
  - with no host, the job logs `disabled` and no row changes;
  - the log line matches exactly, including `unknown_24h` and the alerts waiting for the cap, with planted values absent.
- Commit: `feat: skip alerts for closed issues and report each run`.

Phases 5a and 5b use real beat and worker processes, the local Redis (database 14, as in step 6) and a real SMTP server. No eager mode. Beat runs step 6's test schedule: the real entries with shorter intervals.

**Phase 5a: live run**
- Tests:
  - **the `send_alerts` entry, sent through beat's own app, lands in the `jobs` queue with an expiry, and `celery` stays empty**;
  - a stored event becomes one email, with no task sent by hand;
  - the same scheduled message delivered twice sends one email;
  - with the mail server stuck, the rollup still runs on time;
  - worker logs hold only fixed lines, and broker messages hold no arguments.
- Commit: `test: send alert email live from the schedule`.

**Phase 5b: crashes**
- Tests:
  - **kill the worker (SIGKILL) while the server holds its answer, then start it again: the server has exactly one message**, the row is `failed` with a `sent_at`, and the next run logs `unknown_24h=1`;
  - **kill it after the claim but before the message: no email, and none after a restart.** This is the miss D1 accepts;
  - kill it before the claim: the restarted worker sends one email;
  - **kill only the job's process during a send: exactly one `failed` line for `send_alerts`**, and no second email;
  - SIGTERM during a send finishes that send and records it.
- Commit: `test: prove alerts are sent at most once through real crashes`.

**Phase 6: in the end-to-end stack**
- Add a fake mail server with TLS to `e2e/compose.yaml`, on a network the sample app can't reach. The `development` alert rule is the one step 6's phase 9b adds (F9).
- Tests:
  - an error in the sample app becomes one email with the right app and link, and no error type;
  - the scan covers every received email, headers included, and the new container's log, and finds nothing;
  - a value planted in an email is found.
- Commit: `test: check alert email in the end-to-end stack`.

**Phase 7: docs**
- An email section in `tracker/README.md` (settings, what each status means, what to do about "may have been sent"), the section 8 changes, and notes from the build here.
- Commit: `docs: document the step 7 alert email`.

If a phase needs a migration or a new grant, I stop and ask. I don't expect either.

## 8. Changes to other documents

Listed here only. Made in phase 7, once you approve.

| Document | Change |
|---|---|
| `system-design.md` 4, schedules | "Send email" becomes a job that runs every minute and reads `pending` rows. Nothing is queued per alert, and Celery doesn't retry (D2, D3) |
| `system-design.md` 4, cooldown | The unique constraint stops two *rows* for one alert. The claim is what stops two *emails* for one row |
| `system-design.md` 4, global cap | New issues go first and wait for a free slot, up to 24 hours. Only regressions and spikes are suppressed (D5) |
| `system-design.md` 4, alert content | The subject holds the app only, unless compliance allows the kind. The body holds the app and link only, unless compliance allows the error type (D4) |
| `system-design.md` 2, `alert_log` | What `failed` with and without a `sent_at` means |
| Step 8 | Serve `/issues/<id>/`; label "may have been sent"; show suppressed alerts, and that a new-issue alert may be waiting for the hourly limit |
| Step 10 | Mail settings go to the `jobs` service only, and it alone may reach the mail server. ECS stop timeout of 120 seconds for it, so a deploy doesn't kill a send. Alarms on `unknown_24h`, suppressed alerts, a repeated mail failure and the oldest `pending` age |

## 9. Assumes from step 6

Step 6 is planned but not built. Recheck before building:

- `jobs/` has the layout in step 6's D1, and `describe` and the role check are in `config/database.py`.
- The advisory lock is held by the session, not a transaction, so it lasts while the job sends outside one.
- Step 6 writes `pending` and `suppressed` rows only, and leaves `attempts` and `sent_at` alone.
- **The cooldown runs from the `created_at` of the last alert that wasn't suppressed**, not from its `window_start` or `sent_at`. A `failed` alert counts towards it and a `suppressed` one doesn't. So an alert held back by the cap doesn't silence the next one.
- Step 6's phase 9b adds a `development` new-issue rule to the end-to-end stack only, and it is still there when phase 6 runs.
- The live-run harness can start a worker, kill it or only its job process, and start it again. It has the test schedule from phase 9a1.
- The parent process writes a `failed` line for any killed job (step 6, phase 2c), and the rules fixture exists (phase 4b).

## 10. Risks

| Risk | Mitigation |
|---|---|
| An email is lost in a crash and nobody notices | `unknown_24h` in every log line, an alarm in step 10, and the issue stays on the screens |
| The mail service itself delivers one accepted email twice | Outside our control. The fixed `Message-ID` lets some mail systems drop it |
| A patient's name inside a class name reaches the inbox | The error type is off by default. Turning it on brings back this known contract gap, so compliance must approve it first |
| A wrong mail setting goes unnoticed | Alerts wait up to 24 hours, and every run logs the failure |
| A flood hides an important new issue behind the cap | New issues go first and wait for a slot, up to 24 hours. Suppressed and waiting alerts are counted in the log and shown on the screens |
| Identical subjects are grouped into one conversation by mail programs | Accepted for now. Allowing the kind in the subject would help |
| A bad deploy sends to the wrong inbox | One address, from settings, with nothing secret in the email and a link that needs sign-in |

## 11. Verification

```
docker compose up -d --wait postgres redis
uv pip install --python .venv/bin/python -r requirements-dev.txt
.venv/bin/pytest                               # contract + catcher, unchanged
(cd tracker && ../.venv/bin/pytest)            # includes the live crash tests; coverage >= 80%
(cd tracker && ../.venv/bin/python manage.py makemigrations --check --dry-run)
(cd e2e && ../.venv/bin/pytest)
```

By hand: start the receiver, the `jobs` worker, beat and a local `aiosmtpd`. Post a report and read the email.

Done when:

- all three suites pass three times in a row;
- coverage is at least 80%;
- there is no new migration, and the privilege map test passes unchanged;
- phases 0 to 7 are local commits on `step-7-email`, with nothing pushed.
