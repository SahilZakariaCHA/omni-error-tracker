# Step 7: email alerts

Branch `step-7-email`, from `main` once step 6 is merged. I'll check the branch and HEAD before each commit. Tests come first in every phase (RED, then GREEN), with one commit per phase and each phase under 20 minutes. If a phase runs over, I commit the part that passes and split the rest. Nothing is pushed. **After each phase I stop with a 3-line summary (what was built, test count, anything open) and wait for you.**

I planned this myself, without subagents. I checked it against `CLAUDE.md`, `docs/build-plan.md`, `docs/design/system-design.md` (sections 2, 4, 6 and 9), the step 5 and 6 plans, the code in `tracker/`, and the installed Django 5.2.20 mail backend and Python `smtplib`. Steps 5 and 6 aren't built yet, so section 9 lists what to recheck.

## 1. Context

Step 6 decides which issues deserve an alert and stores each one in `alert_log` as `pending`. Step 7 emails them to the one shared inbox.

When this step is done:

- a `pending` alert is emailed within about a minute;
- **no alert is ever emailed twice**, even after a crash, a lost connection, a database failure or two runs at once;
- `sent` means the mail server accepted the email. It can't prove that it reached the inbox (section 10);
- an alert the mail server didn't accept, or may not have, is visible and raises an alarm;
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
| F5 | Called the usual way, Django's mail backend connects, sends and closes in one call. A dropped connection then raises the same error whether or not the email went out. | We call `open()`, `send_messages()` and `close()` separately. That isn't enough: `send_messages()` covers the sender, the recipient and the message, and a lost connection raises the same error at each. So a small subclass of `smtplib`'s two connection classes notes when the message body starts to go out. |
| F6 | `smtplib` errors contain the server's reply and the email addresses. | Logs hold the error's class and numeric code only. |
| F7 | `CLAUDE.md` allows only app, error type and a link. The system design also wants the alert kind in the subject, if compliance agrees. | `CLAUDE.md` wins: the kind is off by default (D4). |
| F8 | By default Django puts the machine's host name in `Message-ID` and in its greeting to the mail server, which often copies the greeting into the email's headers. | We set our own `Message-ID`, and the subclass greets with the sender's domain, so no internal name leaves. |
| F9 | Step 5's sample app must use `development` keys, and step 6's default rules cover production only. | **Step 6's phase 9b test ("an error in the sample app becomes a `pending` alert") can't pass without a `development` rule.** Step 6's phase 9b now adds one, in the end-to-end stack only. Phase 6 here reuses it. |

## 3. Decisions I need from you

**Approved**, with the error type off by default (D4), and new issues first at the cap (D5, changed after the step 6 review). D3's retry times count from each refusal (changed after the step 7 review).

| # | Decision | Recommendation |
|---|---|---|
| D1 | **Possible double or possible miss** | **Never send twice.** If we can't tell whether an email went out, we don't resend. The cost: a crash or dropped connection at the wrong moment can lose one email. For a new issue that is its only one. The row shows as `failed`, the log counts it, and the issue is still on the screens. |
| D2 | **How sending starts** | A scheduled job, `send_alerts`, every minute on the `jobs` queue, as `tracker_worker`. No message per alert, so nothing is lost if Redis is. |
| D3 | **Retries** | Only when the email certainly didn't go out. If the mail server can't be reached, the alert stays `pending` and costs no attempt. If the server refuses it, or the connection fails before the message body starts, that uses one of up to 8 attempts. The waits between them are counted **after each refusal**, and add up to 23 hours. 24 hours after it was raised, a `pending` alert becomes `failed`, because old news isn't worth sending. |
| D4 | **Content** | Subject: `Error alert: <app>`. Body: app and link only. **The error type is off by default until compliance approves it**, because a class name can hold a patient's name. If it is turned on, it goes in the body and never the subject, because mail systems log subjects and phones show them on lock screens. The app is its contract name, not the free-text display name. |
| D5 | **Over the hourly cap** | At most 30 emails in 60 minutes. **New issues are always sent first.** Over the cap, a new-issue alert stays `pending` and waits for a free slot, up to D3's 24-hour limit, because it is the only one that issue ever gets. A regression or spike becomes `suppressed` and is never emailed. The log line counts both, so step 10 can raise an alarm. Among new issues, the app with the fewest emails in the last hour goes first, so one app's burst can't hold up the others. |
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
3. If 20 seconds have passed, stop. Otherwise pick the next alert that is due: **new issues first**, then regressions and spikes. Among new issues, the app with the fewest emails in the last 60 minutes goes first, then the oldest alert, then the lowest ID. Regressions and spikes go oldest first. If there is none, stop without contacting the mail server.
4. If its issue is gone or no longer unresolved, mark it `suppressed` and go to 3.
5. If the cap is reached, mark every due regression and spike alert `suppressed`, leave the new-issue alerts `pending`, and stop.
6. **Build** the message, then **open** the mail connection. If either fails, stop. Nothing has changed.
7. **Claim** the alert in its own committed transaction. If that changes no row, another run has it: close the connection and go to 3.
8. **Send**, outside any transaction.
9. **Record** the result, then close the connection. An error while closing is logged and never changes the result.
10. Go to 3, or stop after any failure.

Each email uses its own connection. At 30 an hour that costs nothing, and an idle connection can't die between two emails.

**The claim** is what prevents doubles:

```sql
UPDATE alert_log SET status = 'failed', attempts = attempts + 1,
       sent_at = COALESCE(%s::timestamptz, clock_timestamp())
 WHERE id = %s AND status = 'pending'
RETURNING attempts
```

Only one run can move a row out of `pending`, and only `pending` rows are sent. The row says `failed` until we know better, so a process that dies at any point after this leaves a row nobody will send again. No clean-up job is needed.

**The clock.** The claim uses the database's clock at that moment, never the job's start time. The parameter is empty in production, and only a test passes its own time. The job's other statements read the time the same way.

**What the result depends on** is whether the message body had started, not the error's class:

- **Before it,** the email certainly didn't go out. Any error puts the alert back to `pending`, with the attempt used: a refusal, a lost connection, a timeout, a bad address, or Celery's soft time limit.
- **After it,** only a real 4xx or 5xx answer is a refusal: an `SMTPDataError` with a code from 400 to 599. Everything else is unknown, the soft time limit included. So is the "500" that `smtplib` makes up when an answer's line is too long.

The subclass sets its mark just before the first byte of the body. In this Python version `smtplib` sends commands as text and only the body as bytes, so overriding `send` is enough. Django's backend takes the subclass through `connection_class`.

| What happened | `status` | `sent_at` | Sent again? |
|---|---|---|---|
| Mail server unreachable, TLS or login failed (before the claim) | `pending` | unchanged | Yes, next run |
| Server accepted it | `sent` | set | No |
| Refused, or any error before the body starts, attempts left | `pending` | set: the last attempt | Yes, when due |
| Refused with a 4xx or 5xx answer after the body, attempts left | `pending` | set: the last attempt | Yes, when due |
| New issue, over the hourly cap | `pending` | unchanged | Yes, when a slot is free |
| Regression or spike, over the hourly cap | `suppressed` | cleared | No. Certainly not sent |
| Issue closed or gone before the send | `suppressed` | cleared | No. Certainly not sent |
| Refused for the 8th time, or over 24 hours old | `failed` | cleared | No. Certainly not sent |
| Any other error once the body has started | `failed` | set | No. **May have been sent** |
| Worker killed after the claim | `failed` | set | No. May have been sent |
| Accepted, but the database failed before the result was recorded | `failed` | set | No. Was sent |
| Refused, but the database failed before the result was recorded | `failed` | set | No. Wasn't sent, but shows as "may have been sent". Safe and visible |

So `failed` with a `sent_at` means "may have been sent", and step 8 must label it that way. On a `pending` row, `sent_at` is the time of the last attempt. That is why it is cleared when such a row is given up or suppressed.

**When a refused alert is due again.** It waits 5, 10 and 45 minutes, then 2, 3, 6 and 11 hours, each counted from `sent_at`, for attempts 2 to 8. An alert that is first tried at once reaches its 8th attempt after 23 hours. One that waited first gets fewer attempts before its 24 hours are up, but never a burst of them. This needs no new column. 5xx answers are retried too: every alert has the same sender and recipient, so a 5xx is almost always a wrong setting that someone will fix, not a bad message.

**The cap** counts rows that aren't `pending` and whose `sent_at` is in the last 60 minutes. That includes "may have been sent", so it never undercounts. The query also narrows on `created_at` in the last 26 hours, which is indexed: an alert can be sent when almost 24 hours old, so a shorter limit would miss it. The count for each app's turn uses the same rows. A waiting new-issue alert costs no attempt.

**A burst.** One app's 300 new issues take about 10 hours to send. Other apps' new issues don't wait behind them, because the app with the fewest emails goes first. Over about 720, the rest of that app's own alerts become `failed` at 24 hours; they count as expired and as `not_sent`. While new issues wait, every regression and spike that comes due is suppressed, and a suppressed regression isn't raised again until the issue is resolved and comes back.

**The email**

```
Subject: Error alert: sample-app

App: sample-app
https://tracker.example.test/issues/123/
```

With `ALERT_EMAIL_SHOW_ERROR_TYPE=true`, a line such as `Error type: records.lookup.RecordNotFound` comes after the app.

- Plain text only: no HTML, images or tracking.
- The link holds only the issue's ID, and the page needs sign-in. Step 8 must serve `/issues/<id>/`.
- `Message-ID` is `<alert-ID.created_at@sender's domain>`, with `created_at` in microseconds. It is the same on every attempt. The time keeps a second installation or a rebuilt database, whose numbers start again at 1, from repeating an ID. Some mail systems use it to drop doubles, but nothing here relies on that. `Auto-Submitted: auto-generated` stops out-of-office replies.

**TLS.** STARTTLS or implicit TLS is required unless the mail server is on loopback. Django checks the certificate against the system's trusted CAs.

**Settings.** `ALERT_EMAIL_HOST`, `_PORT`, `_USER`, `_PASSWORD`, `_SECURITY` (`starttls` or `tls`; `none` on loopback only), `_FROM` and `_TO`, plus those in section 4. If the host is set, the rest must be complete, and user and password come together or not at all. Both addresses are checked at start-up with Django's own parser, which would otherwise refuse a bad one only while sending. Only the `jobs` service gets them. The `cleanup` worker and beat start without them.

**Time limits.** 10 seconds for each mail step, but **60 seconds for the answer to the message**, because some servers scan it first. The subclass sets the 60 seconds once the body is out, and the next command puts it back to 10. Each database statement gets 5 seconds.

The slowest run, with every step just inside its limit:

| Part | Seconds |
|---|---|
| Earlier work in the run, up to the 20-second stop | 20 |
| Pick the alert, check its issue, count the cap: 3 statements | 15 |
| Open: name lookup, connect, greeting, EHLO, STARTTLS, TLS handshake and EHLO again, at 10 each | 70 |
| Log in: 5 exchanges, if the server offers all three methods and only the last works | 50 |
| Claim | 5 |
| Sender, recipient, DATA and the body, at 10 each | 40 |
| **The answer to the message** | **60** |
| Reset after a refusal | 10 |
| Record, close, and count for the log line | 20 |
| **Total** | **290** |

So the **soft limit is 300 seconds and the hard limit 330**. The 30 seconds between them cover recording, closing and logging after the soft limit. Three things can take longer than the table: a slow name lookup, which `smtplib` doesn't limit, a mail host with several dead addresses, and a server that sends its answer a few bytes at a time. The soft limit ends those, with the result above.

- **Step 8** shows "Sending" for up to 6 minutes after the claim, just over the hard limit.
- **Step 10's stop timeout doesn't fit.** Fargate allows 120 seconds at most. A send that is already claimed when the stop arrives needs at most 115 (40 + 60 + 10 + 5), so it finishes. But with a very slow mail server, a run that claims *after* the stop arrives can be killed during the send. That alert is `failed` with a `sent_at`: at most one per deploy, never a double, and counted in `unknown_24h`.

A stuck mail server holds one of the `jobs` worker's two processes for up to 5.5 minutes. The other jobs keep running, and the `send_alerts` runs in between log `skipped`.

**Logging.** One fixed line per run, as in step 6: job, status, duration, and counts of sent, refused, unknown, `suppressed_cap`, `suppressed_closed`, waiting for the cap, and expired. "Refused" includes errors before the body starts. It also gives:

- `unknown_24h`: `failed` rows with a `sent_at` in the last 24 hours, narrowed to `created_at` in the last 50. It is how a possibly lost email shows after the whole worker is killed;
- `not_sent`: `failed` rows with no `sent_at`, created in the last 48 hours. An alert that expired or was refused 8 times stays in it for about a day, so one lost alert is still there in the next runs' lines;
- the age of the oldest `pending` alert.

If only the job's process is killed, or it passes its hard limit, step 6's handler in the worker's parent process writes the `failed` line for `send_alerts`, as for any other job.

A mail failure adds only its class and code, such as `SMTPDataError code=554`. `SMTPRecipientsRefused` keeps its code next to the address, so only the code is taken.

## 6. Skill advice: used and rejected

All three skills are installed. `hipaa-compliance` is a short entry point that defers to `healthcare-phi-compliance`, so I read that too. They are advice only: `CLAUDE.md`, the system design and the step 6 plan win.

**django-celery**

| Advice | Verdict |
|---|---|
| Claim ownership before external I/O, then record the result | **Used.** It is the core of section 5 |
| Guard updates with the expected status | **Used**, in the claim |
| Eager mode proves nothing about retries, acknowledgement or crashes; test with a real broker | **Used.** Phase 5 runs real processes. `CELERY_TASK_ALWAYS_EAGER` isn't set anywhere |
| Soft and hard time limits; a lock against overlapping runs; one beat | **Used**, already in step 6 |
| `autoretry_for`, `retry_backoff`, `self.retry` | **Rejected.** They retry on an error's class, and a lost connection has the same class before and after the message body starts. A retry would send some alerts twice |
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
| Retry in a loop with backoff inside the process | **Rejected.** It would hold a worker while sleeping. The delay comes from `sent_at` and the schedule |
| Log full error context on the server | **Rejected.** It would log addresses and mail server text |
| `AppError` hierarchy, status codes, JSON envelope, user messages | **Not relevant.** This job has no API or user. Three outcomes (accepted, refused, unknown) are enough |

## 7. Phases

In each phase: write the tests and watch them fail; implement; run the tracker suite (coverage at least 80%), the root suite and `ruff`; then commit. Every test that commits or runs live, and needs alert rules, uses step 6's rules fixture. Without it the rules may be gone, and a "no email" test would pass for the wrong reason.

**Phase 0: the plan.** Recheck section 9 and note any differences here. Commit: `docs: recheck step 7 plan against step 6`.

**Phase 1: settings**
- Tests:
  - no host means disabled, and the `cleanup` settings and beat still load;
  - with `ALERT_EMAIL_SHOW_ERROR_TYPE` unset, the error type is off; anything but `true` or `false` is refused;
  - each bad value is refused, naming the variable and never the value: a partial setup, two recipients, a line break in an address, no TLS off loopback, a sender or recipient address that Django can't parse, a plain HTTP base URL off loopback, a base URL with a path (`https://host/tracker`), a cap of 0. A base URL ending in a single `/` gives the same link as one without.
- Commit: `feat: add settings for alert email`.

**Phase 2: the message**
- Tests, with Django's test email backend:
  - subject, body and headers match exactly, for both values of each of the two switches;
  - **by default the error type appears nowhere, headers included; when on, it appears once, in the body only;**
  - the kind, environment, route, task, frames, counts and display name never appear, checked with an issue where each has a planted value;
  - the link holds only the base URL and the issue ID;
  - `Message-ID` is the same on a second attempt and holds no host name. **The same alert number with another `created_at` gives a different one**;
  - every `fake_phi/receiver` fixture that is stored gives a clean email, for both values of the error type switch. The known gap (a name inside a class name) is its own test: it doesn't appear by default, and does with the error type on.
- Commit: `feat: build the alert email`.

Phases 3a to 3c run against a real local `aiosmtpd` server, with small time limits so they are quick. `SSL_CERT_FILE` makes its test certificate trusted, with no change to the code.

**Phase 3a: connecting**
- Tests:
  - **one email is accepted with `starttls`, and one with `tls`**;
  - each of these fails at `open()` with its own error, and the server receives no message: a wrong certificate (`SSLCertVerificationError`), no STARTTLS (`SMTPNotSupportedError`), a wrong password (`SMTPAuthenticationError`), and an unreachable server;
  - the greeting holds the sender's domain and not the machine's name;
  - no description holds an address or the server's text.
- Commit: `feat: connect to the mail server over required TLS`.

**Phase 3b: failures before the message body**
- Tests, each giving "refused":
  - a 4xx and a 5xx at the sender, the recipient and DATA. The code is reported, without the address;
  - **the connection dropped, and a timeout, at each of the same three**;
  - **the soft time limit while the server stalls at the recipient**, raised by a timer signal as Celery raises it.
- Commit: `feat: tell when an alert email certainly didn't go out`.

**Phase 3c: failures after the message body starts**
- Tests:
  - a real 4xx and 5xx answer to the message gives "refused";
  - **these give "unknown": the connection dropped before the answer, a timeout there, the soft time limit there, an overlong "250" answer, and an answer that isn't a valid code**;
  - an answer that takes longer than the normal limit but less than the long one gives "accepted", and the next command is back on the normal limit;
  - an error while closing doesn't change "accepted".
- Commit: `feat: treat every unclear answer as possibly sent`.

**Phase 4a1: claim and send**
- The job, its task and its schedule entry. Step 6's phase 2a and 9a1 tests go from five jobs to six, with this job's interval, expiry and limits (300 and 330 seconds).
- Tests, as the worker role:
  - an accepted email gives `sent`, and an unreachable server changes nothing and costs no attempt;
  - the claim is committed before the server sees the message (checked from a second connection while the server holds its answer);
  - no transaction is open during the send;
  - **with no time passed in, `sent_at` is when the claim was made, not when the job started** (the server delays its greeting). With one, it is exactly that time.
- Commit: `feat: send pending alerts from the schedule`.

**Phase 4a2: record what happened**
- Tests, as the worker role:
  - refused before and after the body gives `pending`, one attempt used and `sent_at` kept;
  - an unknown result gives `failed` with a `sent_at`, and no later run sends it;
  - **a soft time limit before the body gives `pending` with one attempt used; after it, `failed` with a `sent_at`**;
  - the run stops after a failure, and its connection is closed.
- Commit: `feat: record each alert's result`.

**Phase 4b: never twice**
- Tests:
  - **two runs at once, on two connections with the lock bypassed, send one email. Both pick the same alert before either claims it:** each waits for the other, once, when opening its connection;
  - a database failure after acceptance never leads to a second email;
  - a database failure after a refusal leaves `failed` with a `sent_at`.
- By hand, once: remove `AND status = 'pending'` from the claim, and the first test must fail. Then do the same with the check for a claim that changed no row.
- Commit: `test: prove two runs can't send one alert twice`.

**Phase 4c: retry times**
- Tests:
  - each wait, just before and just after it, counted from the last refusal;
  - **an alert first refused at 12 hours old isn't tried again a minute later**, but is after 5 minutes;
  - the 8th refusal, and just under and over 24 hours. Both ends give `failed` with `sent_at` cleared, also for an alert that was refused before.
- Commit: `feat: space out retries after each refusal`.

**Phase 4d: the cap, new issues first**
- Tests:
  - **a burst of 40 spikes, all older than one new issue: the new issue is the first email**, then 29 spikes, and 11 spikes are `suppressed`;
  - the cap is already used up when a new issue arrives: it stays `pending` with no attempt used, a due regression and a due spike become `suppressed`, and **the new issue is emailed once the oldest email is over 60 minutes old**, ahead of a spike that came later;
  - a new issue still waiting just under 24 hours is sent when a slot frees; just over, it is `failed` with no `sent_at`;
  - for regressions and spikes alone, the 30th email goes and the 31st is `suppressed`, with `sent_at` cleared if it was refused before;
  - rows that may have been sent count towards the cap, and refused ones don't, even though they have a `sent_at`;
  - **30 alerts created 23 hours ago and sent 10 minutes ago use up the cap.**
- Commit: `feat: cap alert email and send new issues first`.

**Phase 4e: turns between apps**
- Tests:
  - **40 new issues wait from app A and one newer one from app B: B's is among the first two emails**;
  - **app A has used up the cap and still has alerts waiting: the next free slot goes to app B**;
  - with equal counts the oldest goes first, then the lowest ID.
- Commit: `feat: stop one app's burst from holding up the others`.

**Phase 4f: closed issues**
- Tests:
  - a resolved, ignored or deleted issue gives no email, and `sent_at` is cleared if the alert was refused before;
  - one issue can't flood the inbox: step 6's cooldown and this job together, with a controlled clock (the owner sets `created_at` after each run, as in step 6);
  - with no host, the job logs `disabled` and no row changes.
- Commit: `feat: skip alerts for closed issues`.

**Phase 4g: the log line**
- Tests:
  - the line matches exactly, including the alerts waiting for the cap, with planted values absent;
  - **an alert expires in one run, and the next run's line still shows it in `not_sent`.** The same for an 8th refusal;
  - an alert that may have been sent at 23 hours old is still in `unknown_24h` two hours later;
  - the cap and a closed issue are counted separately.
- Commit: `feat: report each alert run in one line`.

Phases 5a to 5c use real beat and worker processes, the local Redis (database 14, as in step 6) and a real SMTP server. No eager mode. Beat runs step 6's test schedule: the real entries with shorter intervals.

**Phase 5a: live run**
- Tests:
  - **the `send_alerts` entry, sent through beat's own app, lands in the `jobs` queue with an expiry, and `celery` stays empty**;
  - a stored event becomes one email, with no task sent by hand;
  - the same scheduled message delivered twice sends one email;
  - with the mail server stuck, the rollup still runs on time;
  - worker logs hold only fixed lines, and broker messages hold no arguments.
- Commit: `test: send alert email live from the schedule`.

**Phase 5b: the worker is killed**
- Tests:
  - **kill the worker (SIGKILL) while the server holds its answer, then start it again: the server has exactly one message**, the row is `failed` with a `sent_at`, and the next run logs `unknown_24h=1`;
  - **kill it after the claim but before the message: no email, and none after a restart.** This is the miss D1 accepts;
  - kill it before the claim: the restarted worker sends one email.
- Commit: `test: prove alerts are sent at most once through real crashes`.

**Phase 5c: the job is killed or stopped**
- Tests:
  - **kill only the job's process during a send: exactly one `failed` line for `send_alerts`**, and no second email;
  - **Celery's real soft limit, set to a few seconds in the test schedule:** with the server stalled at the recipient the row is `pending`, and with it stalled after the body the row is `failed` with a `sent_at`;
  - SIGTERM during a send finishes that send and records it.
- Commit: `test: check alert email through time limits and shutdown`.

**Phase 6: in the end-to-end stack**
- Add a fake mail server with TLS to `e2e/compose.yaml`, on a network the sample app can't reach. The `development` alert rule is the one step 6's phase 9b adds (F9).
- Set `ALERT_EMAIL_HOURLY_CAP` to 200 in this stack only. Every new issue there raises an alert, so the tests before this one may use up close to 30 emails in the hour, and this test's own alert would then wait. The default stays 30, and phase 4d still tests it.
- Tests:
  - an error in the sample app becomes one email with the right app and link, and no error type;
  - the scan covers every received email, headers included, and the new container's log, and finds nothing;
  - a value planted in an email is found.
- Commit: `test: check alert email in the end-to-end stack`.

**Phase 7: docs**
- An email section in `tracker/README.md` (settings, what each status means, what to do about "may have been sent", and the restore step in section 8), the section 8 changes, and notes from the build here.
- Commit: `docs: document the step 7 alert email`.

If a phase needs a migration or a new grant, I stop and ask. I don't expect either.

## 8. Changes to other documents

Listed here only. Made in phase 7, once you approve.

| Document | Change |
|---|---|
| `system-design.md` 4, schedules | "Send email" becomes a job that runs every minute and reads `pending` rows. Nothing is queued per alert, and Celery doesn't retry (D2, D3) |
| `system-design.md` 4, cooldown | The unique constraint stops two *rows* for one alert. The claim is what stops two *emails* for one row |
| `system-design.md` 4, global cap | New issues go first and wait for a free slot, up to 24 hours. Only regressions and spikes are suppressed. Apps take turns: the one with the fewest emails in the last hour goes first (D5) |
| `system-design.md` 4, alert content | The subject holds the app only, unless compliance allows the kind. The body holds the app and link only, unless compliance allows the error type (D4) |
| `system-design.md` 2, `alert_log` | What `failed` with and without a `sent_at` means, and that on a `pending` row `sent_at` is the last attempt |
| Step 8 | Serve `/issues/<id>/`; label "may have been sent"; show suppressed alerts, and that a waiting alert may be over the hourly limit, or refused and due again. A `pending` alert may have a `sent_at`. "Sent" means accepted by the mail server. "Sending" lasts up to 6 minutes |
| Step 10 | Mail settings go to the `jobs` service only, and it alone may reach the mail server. ECS stop timeout of 120 seconds for it, which is Fargate's maximum and doesn't cover the slowest run (section 5). Alarms on `unknown_24h`, `not_sent`, `suppressed_cap`, a repeated mail failure and the oldest `pending` age. The alarm for "no successful line" must allow for a slow run, which makes up to 5 runs log `skipped` |
| Step 10, turning email on | Someone confirms that a first email arrived. Bounces go to a mailbox someone reads, or raise an alarm. Alerts already over 24 hours old expire in the first run, so expect `not_sent` then |
| Step 10, restoring a backup | Before the `jobs` worker starts, every `pending` alert becomes `failed`, and an empty `sent_at` is set to its `created_at`. Some were emailed after the backup, so "may have been sent" is the honest label, and none goes out twice |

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
| `sent` but never arrived: a wrong inbox address, or the mail service blocks it later | We can't see it from here. Step 10 confirms a first email and watches bounces |
| Restoring a backup sends old alerts again | The restore step in section 8 |
| A deploy kills a send while the mail server is very slow | At most one alert, never a double, and it shows in `unknown_24h` (section 5, time limits) |
| A wrong mail setting goes unnoticed | Alerts wait up to 24 hours, and every run logs the failure |
| A flood hides an important new issue behind the cap | New issues go first and wait for a slot, up to 24 hours, and apps take turns. Suppressed and waiting alerts are counted in the log and shown on the screens |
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
