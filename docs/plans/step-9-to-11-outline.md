# Steps 9 to 11: outline

An outline, not a plan. Each step gets its own full plan, like steps 3 to 8, once its blocking questions are answered. I wrote it myself, without subagents.

I checked it against `CLAUDE.md`, `docs/build-plan.md`, `docs/design/`, every plan in `docs/plans/`, `docs/decisions/`, and the code where a claim depends on it. I can't see `cha-platform-infra`, the 12 app repos or the frontend, so anything about them is a question here, not a fact.

## 1. The short version

- **Step 9 has to be split.** The build plan puts the whole security review before the deployment. But encryption at rest, network limits and a restore test can only be checked on something that is deployed. So: **9a** before step 10 (code, documents, decisions), and **9b** in the middle of step 10 (evidence from staging, then the signature).
- **No real report arrives before that signature.** "Real" includes reports from an app's *staging* environment, because the design sends those to the production tracker.
- **The JavaScript catcher is a project of its own.** It shouldn't hold up the 12 backends.
- **Waiting for answers is now the biggest risk to the dates,** not the building. Section 8 says what to ask first.

```
9a review and documents -> 10a build staging -> 9b evidence and signature -> 10b pilot -> 11a backends
                                                                                      \-> 11b JavaScript catcher
```

## 2. What steps 5 to 8 hand over

Every item, with its source. Only step 8 hands anything to step 11.

### To step 9

| # | Item | Source |
|---|---|---|
| H1 | Apps' own CloudWatch logs aren't covered by this project. Celery and `logger.exception` print error messages there, which may hold patient data | Step 5, C2 |
| H2 | The fake-PHI scan covers every table, container log and Redis. Steps 6 to 8 extend it to the jobs, emails, sessions and pages. Step 9 runs all of it at once | Step 5, phase 5; step 6, 9b; step 7, phase 6; step 8, 8b 9a3 |
| H3 | Retention periods to confirm: events 90 days, hourly counts and alert log 13 months | Step 6, section 4 |
| H4 | Object Lock for 6 years needs approval. It can't be undone | Step 6, section 4 and risks |
| H5 | `verify_audit_exports` is the tool for the audit restore test. Without the database it can't tell that the newest files are missing, unless it is given the last checksum. **Keep that checksum somewhere other than the export bucket** | Step 6, section 5 |
| H6 | The error type stays out of emails until compliance approves it | Step 7, D4 |
| H7 | The alert kind stays out of the subject until compliance agrees | Step 7, section 4 |
| H8 | A written process for removing a report that holds a patient's name. No delete button | Step 8, F9 and section 8 |
| H9 | Identity may sign someone straight back in after the idle limit, so the limit may protect less than it seems | Step 8, F14 |
| H10 | The 8-hour session limit can't be extended. Compliance should agree that it is essential (WCAG 2.2.1) | Step 8, 5.6 |
| H11 | Someone who loses access at Identity keeps it here for up to 8 hours | Step 8, section 4 |
| H12 | Which Identity tier gets which role | Step 8, D6 and risks |
| H13 | Client IP in the audit log: empty until decided | Step 8, section 4 |
| H14 | What the audit log doesn't record: sessions nobody came back to, plain visits without a session, unknown addresses, and the "seconds left" address that the session warning asks | Step 8, 5.4 |

### To step 10

| # | Item | Source |
|---|---|---|
| H15 | gunicorn needs `--bind 0.0.0.0:8000`; the config file sets no address | Step 5, C7 |
| H16 | Postgres's own log: `log_min_error_statement = panic` and `log_error_verbosity = terse`. Otherwise failed statements write stored values into it | Step 5, phase 7 |
| H17 | Plain HTTP is for development only. Staging and production refuse anything but HTTPS | Step 5, C6 |
| H18 | The 100 ms Redis timeout may be short for a first TLS handshake. Recheck on the real network | Step 5, risks |
| H19 | The audit export bucket, its lock and its key policy | Step 6, D10 |
| H20 | Two worker services (`jobs`, `cleanup`), each with its own database login. Neither gets `KEY_HASH_SECRET`: only the receiver and the screens do | Step 6, D2 and phase 1c |
| H21 | Beat: exactly 1 task, stopped before its replacement starts, with the broker address and no database password | Step 6, D2 |
| H22 | `max_connections` of 200, one service deployed at a time, an alarm at 80%. If it can't be raised: at most 3 receiver tasks, or PgBouncer after checking it against the jobs' locks | Step 6, section 5 |
| H23 | Alarms on job lines: `failed`, `disabled`, `incomplete`, `cut_short` (a catch-up that left events uncounted), late audit rows, and **no successful line for a set number of the job's intervals**. That last one also covers a job that is always `skipped`, and no line at all | Step 6, D3, D7, D9 and risks |
| H24 | The first cleanup in each environment starts with `--dry-run` | Step 6, D12 |
| H25 | Backups, because cleanup can't be undone | Step 6, risks |
| H26 | Mail settings go to `jobs` only, and only `jobs` may reach the mail server | Step 7, section 8 |
| H27 | A stop timeout of 120 seconds for `jobs`, Fargate's maximum. It covers a send that has already started, but not the slowest run (290 seconds). With a very slow mail server, a deploy can leave one alert as "may have been sent" | Step 7, sections 5 and 8 |
| H28 | Alarms on `unknown_24h`, `not_sent`, `suppressed_cap` (not alerts suppressed because their issue was closed), repeated mail failures and the oldest `pending` alert. H23's alarm for `send_alerts` must allow for a slow run, which makes up to 5 runs log `skipped` | Step 7, section 8 |
| H29 | OIDC settings go to the screens only | Step 8, section 8 |
| H30 | No query strings in load balancer logs: Identity's callback carries a one-use code | Step 8, 5.5 |
| H31 | A per-IP limit on `/sign-in/` **and its callback, in place before the screens open**. Without it, a stranger can fill the audit log and hold up the screens. A check on staging proves it on the callback too: nothing in the tracker can | Step 8, 5.4 and sections 6 and 9 |
| H32 | A limit of 20 connections on the screens role | Step 8, 5.9 |
| H33 | A trusted header for client IPs, if compliance wants them stored | Step 8, section 4 |
| H34 | Encrypted backups: they hold live session IDs | Step 8, risks |
| H35 | A tight limit on who can change production settings: a different `OIDC_ISSUER` would be a way in | Step 8, 5.2 |
| H36 | The connection budget is now 65 steady and 124 with everything deploying | Step 8, 5.9 |
| H37 | If a pooler is added, the screens' time limits move to the role | Step 8, risks |
| H39 | When email is turned on, someone confirms that a first email arrived. Bounces go to a mailbox someone reads, or raise an alarm. "Sent" only means that the mail server accepted it | Step 7, section 8 |
| H40 | After restoring a backup, and **before the `jobs` worker starts**, every `pending` alert becomes `failed`, with an empty `sent_at` set to its `created_at`. Otherwise alerts emailed after the backup go out again | Step 7, section 8 |
| H41 | Step 10's plan says where TLS ends for the screens. Forms work either way, because the tracker takes its trusted address from `SCREENS_BASE_URL` | Step 8, 5.2 |

### To step 11

| # | Item | Source |
|---|---|---|
| H38 | The Omni Sentry App itself carries the Sentry SDK. Check whether it is one of the 12 repos | Step 8, D1 |

### Older items that nobody has picked up since

You asked for steps 5 to 8. These come from steps 2 to 4, and would be lost if this outline left them out.

| # | Item | Goes to | Source |
|---|---|---|---|
| E1 | A proxy that buffers requests and times out slow clients, and a per-IP limit or WAF, before any public endpoint | 10 | Step 4, section 9; team question 1.4 |
| E2 | The load balancer checks `Host`; the receiver doesn't | 10 | Step 4, section 9 |
| E3 | A runbook for creating the roles by hand, without the local memberships, `CREATEDB` or passwords | 10 | Step 3, D7; tracker README |
| E4 | `secure_database` runs as the admin **after every migration**, not once | 10 | Step 3, D7 |
| E5 | Images pinned by digest | 10 | Tracker README |
| E6 | An alarm for a Postgres server that hangs without disconnecting | 10 | Tracker README |
| E7 | `KEY_HASH_SECRET` can't be rotated until the code handles two schemes, and losing it kills every app key | 9 | Tracker README |
| E8 | Names in code can't be scrubbed | 9 | Contract README |
| E9 | gevent, eventlet and uWSGI are untested with the catcher | 11 | Catcher README |

### Four things I found while checking

| # | Found | What to do |
|---|---|---|
| N1 | **The receiver has no health check address.** It serves one URL and answers 404 elsewhere | Add `/healthz` to the receiver, without a database check, as step 8 does for the screens. If it checked the database, an outage would make ECS restart healthy tasks |
| N2 | **The load balancer's idle timeout has a narrow range: 31 to 34 seconds.** The catcher needs more than 30, and it must stay below gunicorn's 35. AWS's default is 60, which would cause occasional 502s | Set it explicitly. If a proxy sits between them, the same rule applies to each hop |
| N3 | **People who log in to the database leave no audit row.** The readonly role can read every report | Decide in step 9: nobody has that login by default, and each use is approved and logged |
| N4 | **There is no CI.** Every suite is run by hand | Step 10 needs a pipeline before it can deploy safely |

## 3. Step 9: security and HIPAA review

### What it needs

- Steps 5 to 8 merged.
- A named compliance owner with time to review.
- For 9b: staging running, with fake data only.

### What blocks it

| Question | Who |
|---|---|
| Everything in the approval list below | Compliance |
| Which AWS services and mail service the BAA covers | IT, compliance |
| Who the admin is who runs a removal, and who stands in | Team |

### What compliance must approve

| # | Approval | Recommendation |
|---|---|---|
| A1 | The known gap: a patient's name inside a class, function, file or task name can't be caught | Accept in writing, given sign-in, roles, audit and the removal process |
| A2 | The removal process below | Approve |
| A3 | Event retention | 90 days |
| A4 | Hourly counts and alert log retention | 13 months |
| A5 | The audit log for 6 years, with Object Lock in compliance mode | Approve, after a test with a short lock on a throwaway bucket |
| A6 | A public address that accepts reports and nothing else | Approve, with keys, per-key and per-IP limits |
| A7 | Alert emails: app and link only. May the error type or the alert kind be added? | Keep the error type off. Allow the kind; it isn't report data |
| A8 | Which Identity tier gets which role | `super_admin` → Admin and Auditor, `admin` → Developer |
| A9 | Sessions: 15 minutes idle, 8 hours at most, not extendable | Approve |
| A10 | After the idle limit: is Identity's silent sign-in acceptable, and is MFA enforced? | Ask for a fresh sign-in if Identity supports it |
| A11 | Someone who loses access may keep it for up to 8 hours. A revoked app key works for up to 30 seconds more | Accept both |
| A12 | Client IP in the audit log | Store it |
| A13 | What the audit log leaves out (H14) | Accept |
| A14 | Direct database access by people (N3) | None by default; approved and logged each time |
| A15 | Apps' own CloudWatch logs are outside this project (H1) | Accept in writing, and give them an owner |
| A16 | The design for browser errors (step 11b), before it is built | Later. It doesn't block the pilot |
| A17 | The finished checklist, signed | At the end of 9b |

### Removing a report that holds a patient's name

A written process, run by an admin and recorded, with no delete button. For compliance to correct and approve.

1. **Tell.** Whoever sees it sends the compliance owner the page's address. Never the name, a copy or a screenshot.
2. **Decide.** Compliance decides whether it is a patient's name, whether anything must be kept first, and whether it counts as a breach. They approve the removal in their own records and give it a reference.
3. **Stop it coming back.** The name is in the app's *code*, so the next error would store it again. Turn the app off on the tracker's Apps page, or turn off the catcher in the app itself, until its team has renamed it. Don't revoke the key: that can't be undone. The old name stays in that repo's history, which is for its owner.
4. **Delete.** The admin removes the whole issue by its ID: its events first, then the issue. The database then removes its hourly counts, and keeps its alert rows without the issue. A dry run prints the counts first, never the text.
5. **Record, in the same transaction.** One audit row: who, when, the issue's ID, the number of events, a fixed reason code and compliance's reference. If the row fails, nothing is deleted. **Never the name.** Audit rows are copied to storage that nobody can delete from for 6 years.
6. **Look for other copies.**

| Where | What happens |
|---|---|
| Alert emails | Only if the error type was turned on. Deleted from the inbox by hand |
| Database backups | They expire by themselves. Compliance accepts the wait. **After any restore, repeat every removal made since that backup**, using compliance's list |
| The app's own logs | Its owner's job (H1) |
| The tracker's logs, audit log and exports | Nothing to do. They hold no report text, and step 9 proves it |

7. **Confirm.** A second person checks that the page gives 404, and compliance closes the reference.

**One choice for you: how step 4 is run.** I recommend a small tested command, `manage.py remove_report <issue ID>`, which only the admin can run. It isn't a button and no service has access to it. Typing SQL by hand on a production database is easier to get wrong and easier to leave unrecorded. The existing grants look sufficient: cleanup may delete, and screens may add audit rows. A test must prove that.

### Rough phases

**9a, before step 10**

1. Checklist: one row for each component in system design section 6, with its evidence or a gap.
2. `remove_report` and its tests, if you agree.
3. The full fake-PHI run: catcher, database, Redis, screens, emails and every log, with planted values found in each place.
4. Security review of the whole code base: secrets in the repo and its history, dependency vulnerabilities, grants, headers.
5. Documents: the removal process, a restore runbook (including where the last export checksum is kept, H5, and the step for `pending` alerts, H40), secret storage and rotation (E7), and who has access to what.
6. The approval meeting: A1 to A15.

**9b, on staging, with fake data**

7. Evidence: TLS on every hop, encryption at rest, network rules tested from both sides, log samples from CloudWatch and the load balancer.
8. Two rehearsals: restore the database from backup and check the audit exports against the checksum kept elsewhere (H5), then remove a planted report.
9. Fix the gaps, then get the signature (A17).

### Done when

- every checklist row has evidence or an exception that compliance accepted in writing;
- the fake-PHI run finds nothing, and finds every planted value;
- one restore and one removal have been rehearsed on staging, with dates;
- A1 to A15 are answered and the checklist is signed.

## 4. Step 10: staging and pilot

### First: what must be true before real reports arrive

All of it, for the first app and its first environment. **Items 1 to 15 are checked on the production tracker itself, not only on staging.**

**Agreed**

1. The step 9 checklist is signed (A17), including the removal process.
2. Hosting is chosen, and every service used is covered by the BAA.
3. The retention period is set, and the Object Lock decision is made.
4. Someone is named for database problems, even if only in working hours.

**Protected**

5. TLS with verified certificates on every hop: app to load balancer, load balancer to task, task to Postgres, Redis and mail.
6. Postgres, its backups and the export bucket are encrypted with our own key.
7. Only the ingest address is reachable from outside. Postgres and Redis accept only our services.
8. In front of the receiver: a buffering proxy, a slow-client timeout, a per-IP limit and a `Host` check (E1, E2). In front of the screens, before they open: a per-IP limit on `/sign-in/` and its callback (H31).
9. The roles were made from the runbook, with new passwords. `secure_database` has run since the last migration (E3, E4).
10. Postgres's log settings are in place (H16), and no log holds a query string, key or stored value (H30).

**Recoverable and watched**

11. A backup has been restored, and the time it took is written down.
12. The audit export has run, `verify_audit_exports` passes on the result, and its last checksum is noted outside the bucket (H5).
13. Every alarm in H22, H23, H28 and E6 has been set off once on purpose, and reached a person.
14. The cleanup dry run has been read (H24).

**Proven**

15. The fake-PHI run passes against the deployed system, CloudWatch and load balancer logs included.
16. A load test through the real load balancer holds 120 reports a second with nothing lost.
17. A deploy and a rollback have been done under load, with no report lost.

Email isn't on the list. Without a mail server, alerts wait in the database and the issues are still on the screens. Once email is turned on, the first run marks alerts older than 24 hours as not sent, so expect the `not_sent` alarm then. Someone confirms that a first email arrived (H39). It is needed for the pilot's second week.

### What it needs

- 9a finished.
- Access to `cha-platform-infra`, or someone who applies changes for us.
- An AWS staging environment, a container registry and a CI pipeline (N4).

### What blocks it

| Question | Who |
|---|---|
| Where Postgres lives, and why RDS was rejected | Team, IT |
| Which services the BAA covers | IT, compliance |
| Which apps run on Railway and which on AWS; public or limited address; per-IP limit or WAF | Team, IT, compliance |
| The receiver as its own service | Team |
| Terraform conventions, network layout, KMS keys, certificates | IT |
| Identity registration for staging and production; screens internal or public | IT |
| Redis hosting; mail service and inbox | IT, team |
| Pilot apps; do their staging reports go to production? | Team |

### How it might look

- **Services:** receiver, screens, `jobs`, `cleanup`, beat, and one-off tasks to migrate and then secure. One image, different commands.
- **A small nginx container beside each web task.** It would buffer requests, time out slow clients and end TLS inside the task, which covers E1 and part of item 5. It would run beside the screens too. The alternative is to have gunicorn do TLS itself, and then nothing deals with slow clients.
- **Terraform:** separate state for the data (database, bucket, keys) and the services, so a routine deploy can't touch the database. Destroy protection on the data. Secret values never go in Terraform, because its state file would hold them.
- **I don't apply Terraform.** You or IT read the saved plan and apply it.
- **Deploys:** rolling, one service at a time (H22), with automatic rollback on failed health checks. Migrations must work with the old code too, because both run for a moment.

### Rough phases

**10a, staging, fake data only**

1. A full plan, once the blocking questions are answered.
2. `/healthz` on the receiver (N1), and production images pinned by digest (E5).
3. CI: the suites, an image build and a vulnerability scan. The frozen-network test may need its opt-out there.
4. Terraform: network and keys, then the database and Redis, then the bucket. The rate limiter and the job queue need separate Redis database numbers. If ElastiCache is chosen, check first that the chosen setup allows a second one, or plan a second Redis.
5. The roles runbook, the first migration, `secure_database`.
6. Terraform: services, load balancers, proxy, limits (H15, H20, H21, H26, H27, H29, H31, H32), and where TLS ends for the screens (H41).
7. Logs, alarms and their tests, including where bounces go (H39).
8. Identity sign-in on staging, with real roles.
9. Backup, restore, rollback and load tests. This is where 9b happens.

**10b, production and the pilot**

10. Build production the same way, then go through the 17 items.
11. The first pilot app's staging environment. Watch it for two days.
12. Its production environment, then the second app.
13. Remove the Sentry SDK and DSN from each pilot app in the same change that adds the catcher. There is no BAA with Sentry, so the two shouldn't run together.
14. 1 to 2 weeks compared with CloudWatch. Tune the rate limit, spike thresholds and email cap.
15. A short report, and your decision on step 11.

**Turning it off:** `OMNI_ERROR_ENABLED=false` stops one app. Revoking its key stops it from our side.

### Done when

- all 17 items are ticked with a date and a name;
- both pilots have run for at least a week, and every traceback in CloudWatch that the catcher can see has a matching event;
- there is no unexplained 400, 401, 429 or scrubbed report, and no patient data;
- the apps are no slower than before;
- both pilots are free of Sentry.

## 5. Step 11: rollout

### 11a: the remaining backends

**What it needs**

- A pilot you are happy with.
- **A list of the 12 repos: owner, where it runs, Django and Python version, worker type.** It isn't in any document I have. The catcher needs Python 3.10 and Django 4.2, and is untested with gevent, eventlet and uWSGI (E9).
- A place to install the catcher from.

**What blocks it**

| Question | Who |
|---|---|
| The repo list, and whether the frontend and the Omni Sentry App are among the 12 | Team |
| Catcher distribution: private index, tagged git address or copied file | Team, IT |
| Who deploys each app, and when | Team |

**Rough phases**

1. The repo list, and a check of each one against the catcher's limits.
2. The package index, and a one-page install guide with the pilot's lessons.
3. The apps one at a time, simplest first: key, catcher, Sentry out, one deliberate error in staging, then production. Two quiet days before the next.
4. A check of connections and database size after every few apps, against the budget (H36).
5. A final sweep of every repo for Sentry code, packages, settings and DSNs. Then close the Sentry account's projects and revoke its keys.

**Done when**

- all 12 apps report, each with one deliberate error proven from raise to screen;
- the sweep finds no Sentry code, package or DSN;
- the runbooks are handed to whoever is on call.

### 11b: the JavaScript catcher, separately

**Why it is different.** The Python catcher runs on a server we control. A browser can't keep a key, and whoever uses it can send whatever they like. Browser code is also compressed, so its file and function names mean nothing without source maps.

**The design so far** (system design section 7): the browser posts to the frontend's own server, which builds and scrubs the report and holds the key.

**Good news: v1 is enough.** I ran Next.js-style values through the v1 schema:

| Value | Result |
|---|---|
| `app/patients/[id]/page.tsx`, `app/(clinic)/page.tsx`, `pages/[...slug].tsx`, `node_modules/@scope/pkg/index.js` | Accepted |
| `/patients/<id>` | Accepted. `/patients/[id]` isn't, so routes must be converted, as planned |
| `Object.<anonymous>`, `<anonymous>`, `$fetch` | Accepted |
| `async load`, `new Foo`, `#priv` | Refused. The catcher must clean these |
| `.next/server/app/page.js`, `.next/static/chunks/…` | **Refused, so sent as `<redacted>`.** Without source maps, all frames look the same and different errors merge |
| A compressed class name such as `t` | Accepted, but it changes with each release and splits issues |

So source maps are needed for **server-side errors too**, if the build bundles them. The system design suggests starting server-side to avoid that work. That may not hold, and phase 1 checks it.

**One new privacy risk.** In JavaScript, an error's `name` is free text that any code can set. The catcher must accept only names that look like a class, and send `UnknownError` otherwise.

**What blocks it**

| Question | Who |
|---|---|
| Server-side errors first, browser errors later? | Team |
| Approval to collect browser errors through our own server (A16) | Compliance |
| Where the frontend runs, its Next.js version, and how it is built | Team |
| May source maps be stored on the frontend's server, and never published? | Team, IT |

**Rough phases**

1. **A two-day trial:** real Next.js errors, with and without source maps. It answers the question above and replaces the estimate below.
2. Report building and scrubbing in TypeScript, tested against the same fixtures as Python. No other packages.
3. Sending: queue, retries, 401 and 429 handling, as the contract says.
4. Server-side errors, then a pilot. **It can stop here and still be useful.**
5. The browser route: signed-in people only, a limit per session and a size limit. It trusts nothing it receives.
6. Browser errors with source maps, then a pilot.
7. `@sentry/nextjs` out, and the final sweep again.

Errors before sign-in, such as on the login page, won't be reported. That is the price of accepting only signed-in people.

**Done when**

- it passes the shared contract fixtures and its own fake-PHI tests;
- no key and no source map can be downloaded by a browser, and a test proves it;
- the same error in two releases is one issue;
- pages are no slower, and the frontend is free of Sentry.

### What it does to the 10 to 14 weeks

| Scope | Extra, one developer | New total |
|---|---|---|
| No JavaScript catcher | 0 | 10 to 14 weeks |
| Server-side errors only | 1 to 2 weeks | 11 to 16 weeks |
| Server-side and browser errors | 3 to 5 weeks | **13 to 19 weeks** |

**Treat the extra weeks as rough.** I haven't seen the frontend. They assume the catcher counts for nothing in the original figure; the build plan says it "wasn't fully counted", with no breakdown by step. Phase 1 gives a real number.

Two things to weigh against it:

- **Building is ahead.** Steps 1 to 4 were built and reviewed between 17 and 22 December.
- **The rest can't be hurried the same way.** Setting up Postgres ourselves is 1 to 2 weeks (hosting document) and the pilot is 1 to 2. Answers from IT and compliance take as long as they take, and no estimate covers them.

**My recommendation:** keep 10 to 14 weeks as the promise for the 12 backends. Give the JavaScript catcher its own date after phase 1. Until it is done the frontend has `@sentry/nextjs` or nothing. With no BAA, I'd choose nothing, and compliance should confirm.

## 6. Skill advice: used and rejected

All four are installed. They are advice, and our documents win.

| Skill | Used | Rejected, and why |
|---|---|---|
| **deployment-patterns** | Readiness checklist, health checks, rollback rehearsal, images pinned and run as non-root | Blue-green and canary: both run extra copies, and the connection budget allows one service at a time. A detailed health page: it would describe our insides to strangers. A database check in the health check (N1) |
| **terraform-patterns** | Separate state, destroy protection, no secrets in state, a person applies the saved plan | Its folder layout: `cha-platform-infra` has its own. Its RDS example: RDS is ruled out |
| **hipaa-compliance** | BAA before any service, minimum necessary, audited reads, compliance as the approver | Its healthcare reviewer agent: you asked for no subagents. Worth considering for 9a |
| **security-review** | Secrets in git history, dependency scan, limits on public addresses, checks before release | Row-level security, wallets, file uploads: we have none. Rate limits inside every endpoint: the screens' limit is at the load balancer |

## 7. New choices this outline raises

For you, when you review it. They aren't in the tables below, which cover steps 5 to 8 and questions for others.

| # | Choice | Recommendation |
|---|---|---|
| P1 | Split step 9 into 9a and 9b | Yes |
| P2 | `remove_report` as a tested command, or SQL by hand | The command |
| P3 | `/healthz` on the receiver | Yes, in 10a |
| P4 | nginx beside the web tasks | Yes, unless IT already has such a proxy |
| P5 | The JavaScript catcher gets its own date | Yes, after its two-day trial |

## 8. Decisions and open questions

### Decisions needed from you, steps 5 to 8

**You have accepted all 42 decisions, and step 5's 7 conflict proposals.** Step 6 was approved "as a document only", so its decisions are accepted but building it isn't. Four smaller things are still open, listed first.

| Step | # | Decision | Status |
|---|---|---|---|
| 6, 7, 8 | – | Permission to start building each step | **Open.** Step 5 comes first: its phase 1 is done |
| 6, 7, 8 | – | The changes to `system-design.md`, `build-plan.md` and other documents that each plan lists "once you approve" | **Open.** Does approving the plan cover them? I suggest yes, and you see them in each docs commit |
| 7 | – | Should emails also name the environment? `CLAUDE.md` doesn't allow it | **Open, optional.** I suggest no: alerts are for production only |
| 8 | – | Time with me for the screen reader check (8b, phase 9b) | **Open.** A date, near the end of 8b |
| 5 | C1–C7 | The seven conflicts with the docs, as proposed | Accepted |
| 5 | D1 | A separate `e2e/` with its own Compose project | Accepted |
| 5 | D2 | Real TLS from a throwaway CA; new secrets on each run | Accepted |
| 5 | D3 | Postgres and Redis out of the sample app's reach | Accepted |
| 5 | D4 | A second Redis for the sample app | Accepted |
| 5 | D5 | The sample app lives under a fake home folder | Accepted |
| 5 | D6 | Fake PHI from `catcher_inputs.json` only | Accepted |
| 5 | D7 | No database in the sample app | Accepted |
| 5 | D8 | Runs on request; fails if Docker is missing | Accepted |
| 6 | D1 | A `tracker/jobs/` app | Accepted |
| 6 | D2 | Two workers, one per database role; beat on its own | Accepted |
| 6 | D3 | The rollup catches up after an outage, up to 8 days | Accepted, then 7 days became 8 in your step 6 review |
| 6 | D4 | Three default rules, production only; one rule per scope | Accepted, plus your end-to-end `development` rule |
| 6 | D5 | Alerts look back 72 hours | Accepted |
| 6 | D6 | What `window_start` means for each kind | Accepted |
| 6 | D7 | Fixed log lines only | Accepted |
| 6 | D8 | A lock stops overlapping runs | Accepted |
| 6 | D9 | Audit rows exported after 1 hour; repair files for late rows | Accepted |
| 6 | D10 | The S3 writer now, the bucket in step 10 | Accepted |
| 6 | D11 | New packages: Celery at runtime, `boto3`, `moto` | Accepted |
| 6 | D12 | A dry run for the first cleanup | Accepted |
| 7 | D1 | Never send twice, even if one email is lost | Accepted |
| 7 | D2 | A job each minute, no message per alert | Accepted |
| 7 | D3 | Retry only when the email certainly didn't go out | Accepted, then the waits count from each refusal, after your step 7 review |
| 7 | D4 | Email content | Accepted **with your change**: error type off by default |
| 7 | D5 | Over 30 an hour: new issues wait for a free slot, up to 24 hours; regressions and spikes are stored, not sent | Accepted **with your change** |
| 7 | D6 | No email for an issue already closed | Accepted |
| 7 | D7 | Plain SMTP | Accepted |
| 7 | D8 | `aiosmtpd`, for tests only | Accepted |
| 8 | D1 | Screens in this repo, as their own service | Accepted |
| 8 | D2 | 8a reads, 8b changes | Accepted |
| 8 | D3 | A `tracker/screens/` app | Accepted |
| 8 | D4 | Sign-in built last in 8a | Accepted |
| 8 | D5 | No development login | Accepted |
| 8 | D6 | Roles from Identity's claim, through a required map | Accepted |
| 8 | D7 | A rule's new numbers go in the audit row | Accepted |
| 8 | D8 | Alert history for Viewer, Developer and Admin | Accepted |
| 8 | D9 | One small JavaScript file | Accepted |
| 8 | D10 | One dark theme with corrected contrast | Accepted |
| 8 | D11 | Admins can add, rename the display name of, and turn off apps | Accepted |
| 8 | D12 | At most 4 connections per screens task | Accepted |
| 8 | D13 | New packages for sign-in, static files and browser tests | Accepted |
| 8 | D14 | The session table and its grant | Accepted |

Your six review changes to step 8, and fixes M1 to M4, are in the plan. If a phase needs a grant or migration beyond these, I stop and ask.

### Questions for others

**Ask these six first,** in this order. They take longest to answer, or the most work waits for them.

1. **I1** BAA coverage: it limits every other hosting answer.
2. **T1** Why RDS was rejected: it decides the database, and with it most of 10a.
3. **T2** The list of apps and where each runs: it decides the public address and all of step 11.
4. **C1** Retention and **C2** Object Lock: one meeting, and C2 can't be undone.
5. **I2** Identity registration: another team's queue, needed for sign-in on staging.
6. **I3** How `cha-platform-infra` works and who applies changes.

| # | Question | Recommendation | Blocks | Ask |
|---|---|---|---|---|
| | **Team** | | | |
| T1 | Why was RDS rejected, does that rule out Aurora, and where does Postgres live? | Our own EC2 instance (option C), unless the reason doesn't apply to Aurora | All of 10a after planning | **First (2)** |
| T2 | The 12 repos: owner, AWS or Railway, versions, worker type. Are the frontend and the Omni Sentry App among them? | A one-page list | The public address; 11a | **First (3)** |
| T3 | How much data may we lose, how long may it be down, and who is on call? | One zone with tested restores; working hours | Hosting; item 4 | Second |
| T4 | Is the receiver its own service, or inside the Omni Sentry App? | Its own service | 10a services | Second |
| T5 | Which two pilots? | Data Crunch and Smart Route | 10b | Second |
| T6 | Do apps' staging reports go to the production tracker? | Yes, with alerts for production only | 10b keys | Second |
| T7 | The shared inbox address | One address the whole dev team reads | Turning email on | Second |
| T8 | Which people get which role (with compliance)? | As in A8 | Opening the screens | Second |
| T9 | Who runs a removal, and who stands in? | Two named admins | 9a sign-off | Second |
| T10 | Expected reports a day, and how big is a bad day? | Plan for 100,000 a day | Database size; load test | Second |
| T11 | Rate limit, burst, letting reports through if Redis is down, 30-second key cache, key format | Keep as built; tune in the pilot | Nothing | Later |
| T12 | Spike thresholds, cooldowns and the cap of 30 emails an hour | Keep the defaults; tune in the pilot | Nothing | Later |
| T13 | Any objection to HTTPS with keep-alive, or to plain Django pages? | No. The first is built and the second is planned | Nothing | Later |
| T14 | Split the events table by time? | No, unless cleanup logs `incomplete` | Nothing | Later |
| T15 | How do apps install the catcher (with IT)? | A git tag for the pilots, a private index after | 10b, then 11a | Later |
| T16 | JavaScript: server-side errors first? Where does the frontend run, and where may source maps be kept? | Server-side first; maps on its own server | 11b | Later |
| | **IT** | | | |
| I1 | Which AWS services does the BAA cover, and which mail service? | Confirm in writing: EC2, EBS, ECS, Fargate, S3, KMS, ElastiCache, CloudWatch, load balancer, WAF, mail | All of step 10 | **First (1)** |
| I2 | Register the tracker with Identity for staging and production. Is it OIDC, are `sub`, `name` and `tier` always sent, and can it send groups? | OIDC, as the Omni Sentry App does; groups if possible | Sign-in on staging | **First (5)** |
| I3 | `cha-platform-infra`: conventions, network layout, who reviews and applies? Is there a Postgres or a pattern to reuse? | Follow what is there; IT applies | 10a Terraform | **First (6)** |
| I4 | May the receiver have a public address, or only for known addresses? Does Railway offer fixed ones? (with compliance) | Public, one URL only | 10a network | Second |
| I5 | Which per-IP limit or WAF, and is there already a buffering proxy? | A WAF rate rule, plus nginx beside each task | Item 8 | Second |
| I6 | Can the load balancer's idle timeout be set to 31 to 34 seconds? | Yes, 32 (N2) | 10a services | Second |
| I7 | KMS keys: who manages them? Who issues certificates for Postgres and between services? | One key of our own; IT's internal CA if there is one | Items 5 and 6 | Second |
| I8 | What exists for backups: vaults, locked storage, restore drills? | Reuse it, with a restore test each quarter | Item 11 | Second |
| I9 | Which mail service? | Whatever IT already runs under the BAA | Turning email on | Second |
| I10 | Redis: ElastiCache or a container? If ElastiCache, does the setup we'd use allow a second database number? | ElastiCache, with a second small one if it doesn't | 10a data | Second |
| I11 | Screens: internal network only, or public behind Identity? | Internal, if staff have a VPN | 10a network | Second |
| I12 | Which CI and container registry may we use? | Whatever the other repos use | 10a phase 3 | Second |
| I13 | Does Identity enforce MFA, and can it ask for a password again? | Yes to both | A10 | Second |
| I14 | Should HSTS cover all Omni subdomains? | Not from this app | Nothing | Later |
| I15 | Are there savings plans that change the costs? | Ask with T1 | Nothing | Later |
| | **Compliance** | | | |
| C1 | How long do we keep error reports, hourly counts and the alert log? | 90 days, then 13 months for the other two | Cleanup in production | **First (4)** |
| C2 | Object Lock in compliance mode for 6 years? | Yes, after a short test | The audit bucket | **First (4)** |
| C3 | Is the removal process right, and who approves a removal? | As in section 3 | The signature | Second |
| C4 | Is the names-in-code gap acceptable? | Yes, in writing | The signature | Second |
| C5 | Is a public address for reports acceptable? | Yes (A6) | I4 | Second |
| C6 | Session limits, silent sign-in, and up to 8 hours to lose access | As in A9 to A11 | Opening the screens | Second |
| C7 | Which tiers get which role? | As in A8 | Opening the screens | Second |
| C8 | Store client IPs in the audit log? | Yes | Nothing. The column is ready | Second |
| C9 | What the audit log leaves out, and people reading the database directly | As in A13 and A14 | The signature | Second |
| C10 | Who owns patient data in the apps' own logs? | Each app's owner; outside this project | The signature | Second |
| C11 | May emails show the error type, or the alert kind in the subject? | Error type no, kind yes | Nothing. Both are off | Later |
| C12 | Browser errors through our own server, and no error tracking on the frontend until then? | Yes to both | 11b | Later |
