# Steps 9 to 11: outline

An outline, not a plan. Each step gets its own full plan, like steps 3 to 8, once its blocking questions are answered. That plan splits the rough phases below into phases of under 20 minutes, with one commit each. I wrote it myself, without subagents.

I checked it against `CLAUDE.md`, `docs/build-plan.md`, `docs/design/`, every plan in `docs/plans/`, `docs/decisions/`, and the code where a claim depends on it. I can't see `cha-platform-infra`, the 12 app repos or the frontend, so anything about them is a question here, not a fact.

## 1. The short version

- **Step 9 has to be split.** The build plan puts the whole security review before the deployment. But encryption at rest, network limits and a restore test can only be checked on something that is deployed. So: **9a** before step 10 (code, documents, decisions), and **9b** in the middle of step 10 (evidence from staging, then the signature).
- **No real report arrives before that signature.** "Real" includes reports from an app's *staging* environment, because the design sends those to the production tracker.
- **The JavaScript catcher is a project of its own.** It shouldn't hold up the 12 backends.
- **Sentry comes first.** Two backends may still send errors to Sentry, without a BAA. Compliance is asked about that now, not at the pilot (C13).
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
| H5 | `verify_audit_exports` is the tool for the audit restore test. Without the database it can't tell that the newest files are missing, unless it is given the last checksum. **Keep that checksum somewhere other than the export bucket.** The export's log line carries it, with the last ID, on every run | Step 6, section 5 |
| H6 | The error type stays out of emails until compliance approves it | Step 7, D4 |
| H7 | The alert kind stays out of the subject. You have since decided that it stays off (A7) | Step 7, section 4 |
| H8 | A written process for removing a report that holds patient information. No delete button | Step 8, F9 and section 8 |
| H9 | Identity may sign someone straight back in after the idle limit, so the limit may protect less than it seems | Step 8, F14 |
| H10 | The 8-hour session limit can't be extended. Compliance should agree that it is essential (WCAG 2.2.1) | Step 8, 5.6 |
| H11 | Someone who loses access at Identity keeps it here for up to 8 hours | Step 8, section 4 |
| H12 | Which Identity tier gets which role | Step 8, D6 and risks |
| H13 | Client IP in the audit log: empty until decided | Step 8, section 4 |
| H14 | What the audit log doesn't record: sessions nobody came back to (deleted at the next sign-in), plain visits without a session, starting a sign-in, "stay signed in", the "seconds left" address that the session warning asks, unknown addresses, wrong methods (405), `/healthz` and static files | Step 8, 5.4 |

### To step 10

| # | Item | Source |
|---|---|---|
| H15 | gunicorn needs `--bind 0.0.0.0:8000`; the config file sets no address. **Only without nginx beside it.** With nginx (P4), it is `127.0.0.1:8000`, or a plain HTTP port that skips nginx stays open | Step 5, C7 |
| H16 | Postgres's own log: `log_min_error_statement = panic` and `log_error_verbosity = terse`. Otherwise failed statements write stored values into it. **The two don't cover everything:** type errors, such as "invalid input syntax", still quote the value. So the log is treated as sensitive, with limited access and a retention period | Step 5, phase 7 |
| H17 | Plain HTTP is for development only. Staging and production refuse anything but HTTPS | Step 5, C6 |
| H18 | The 100 ms Redis timeout may be short for a first TLS handshake. Recheck on the real network | Step 5, risks |
| H19 | The audit export bucket, its lock and its key policy | Step 6, D10 |
| H20 | Two worker services (`jobs`, `cleanup`), each with its own database login. Neither gets `KEY_HASH_SECRET`: only the receiver and the screens do | Step 6, D2 and phase 1c |
| H21 | Beat: exactly 1 task, stopped before its replacement starts, with the broker address and no database password | Step 6, D2 |
| H22 | `max_connections` of 200, one service deployed at a time, an alarm at 80%. If it can't be raised: at most 3 receiver tasks, or PgBouncer after checking it against the jobs' locks | Step 6, section 5 |
| H23 | Alarms on job lines: `failed`, `disabled`, `incomplete`, `cut_short` (a catch-up that left events uncounted; the alarm checks whether the line appears, not how many there are, because it can repeat every 5 minutes), late audit rows, and **no successful line for a set number of the job's intervals**. That last one also covers a job that is always `skipped`, and no line at all | Step 6, D3, D7, D9 and risks |
| H24 | The first cleanup in each environment starts with `--dry-run`. In production it is repeated before the first real deletion, about 90 days in | Step 6, D12 |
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
| H40 | After restoring a backup, and **before the `jobs` worker starts**, every `pending` alert becomes `failed`, with an empty `sent_at` set to its `created_at`. Otherwise alerts emailed after the backup go out again. It is step 5 of the restore runbook in section 3 | Step 7, section 8 |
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
| E3 | A runbook for creating the roles by hand, without the local memberships, `CREATEDB` or passwords. It lists the memberships that an admin who isn't a superuser needs: the migration role, the audit owner, cleanup and screens. Each admin has their own login | 10 | Step 3, D7; tracker README |
| E4 | `secure_database` runs as the admin **after every migration**, not once | 10 | Step 3, D7 |
| E5 | Images pinned by digest | 10 | Tracker README |
| E6 | An alarm for a Postgres server that hangs without disconnecting | 10 | Tracker README |
| E7 | `KEY_HASH_SECRET` can't be rotated until the code handles two schemes, and losing it kills every app key | 9 | Tracker README |
| E8 | Names in code can't be scrubbed, nor can the rest of the contract's list (A1) | 9 | Contract README |
| E9 | gevent, eventlet and uWSGI are untested with the catcher | 11 | Catcher README |

### Four things I found while checking

| # | Found | What to do |
|---|---|---|
| N1 | **The receiver has no health check address.** It serves one URL and answers 404 elsewhere | Add `/healthz` to the receiver, without a database check, as step 8 does for the screens. If it checked the database, an outage would make ECS restart healthy tasks |
| N2 | **The load balancer's idle timeout has a narrow range: 31 to 34 seconds.** The catcher needs more than 30, and it must stay below gunicorn's 35. AWS's default is 60, which would cause occasional 502s | Set it explicitly. If a proxy sits between them, the same rule applies to each hop |
| N3 | **People who log in to the database leave no audit row.** The readonly role can read every report, and it isn't the only way in (A14) | Decide in step 9: nobody has such access by default, and each use is approved and logged. 10a builds the logging |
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
| A1 | The known gap. Scrubbing can't catch a patient's name in a class, function, file or task name, usernames used as folder names, runs of 7 or 8 digits in `file`, record numbers under 7 digits, phone numbers without an area code, or dates with a 2-digit year or a month name (contract README, "What scrubbing can't catch") | Accept the whole list in writing, given sign-in, roles, audit and the removal process |
| A2 | The removal process below | Approve |
| A3 | Event retention | 90 days |
| A4 | Hourly counts and alert log retention | 13 months |
| A5 | The audit log for 6 years, with Object Lock in compliance mode. **The lock protects the files, not their key:** if the key is deleted, nobody can read them | Approve, with a separate key for the exports, after a test with a short lock on a throwaway bucket. The test is done by hand, because the writer always uses 6 years |
| A6 | A public address that accepts reports and nothing else | Approve, with keys, per-key and per-IP limits |
| A7 | Alert emails hold the app and a link only. The error type and the alert kind stay off, and the environment isn't named | Approve. To turn the kind on later, you must change `CLAUDE.md` first, and compliance must agree |
| A8 | Which Identity tier gets which role | `super_admin` → Admin and Auditor, `admin` → Developer |
| A9 | Sessions: 15 minutes idle, 8 hours at most, not extendable | Approve |
| A10 | After the idle limit: is Identity's silent sign-in acceptable, and is MFA enforced? | Ask for a fresh sign-in if Identity supports it |
| A11 | Someone who loses access may keep it for up to 8 hours. A revoked app key works for 30 seconds more by default, 60 at most | Accept both |
| A12 | Client IP in the audit log | Store it |
| A13 | What the audit log leaves out (H14) | Accept |
| A14 | Every other way to read reports: any database login, the admin's included; a shell on the database host or in a task; snapshots and backups; a service's password. Whoever has the screens' password can also add audit rows under any name | None by default, with named people for each. Approved and logged each time |
| A15 | Apps' own CloudWatch logs are outside this project (H1) | Accept in writing, and give them an owner |
| A16 | The design for browser errors (step 11b), before it is built | Later. It doesn't block the pilot |
| A17 | The finished checklist, signed | At the end of 9b |
| A18 | The load balancer encrypts its connection to our tasks but doesn't check their certificate. AWS offers no such check | Accept in writing (item 5) |
| A19 | A restore can lose recent audit rows. Exports run daily and leave the last hour, so up to about 25 hours of rows may exist only in the database | Accept. A restore to the last minute loses almost none |
| A20 | How long backups and logs are kept. A removed report stays in the backups until they expire, and so do reports past the period in A3 | 35 days for backups, 90 for logs. Settle it before using IT's locked backup storage, whose period may not be shortenable later |
| A21 | During the pilot, each app's owner compares that app's CloudWatch errors with ours. Those logs may hold patient data (H1) | Approve one saved query that returns only the time, exception class and count |
| A22 | The JavaScript catcher, server-side errors included: an addition to the checklist | Later. Signed before its first real report (11b, phase 4) |

### Removing a report that holds patient information

A written process, run by an admin and recorded, with no delete button. It covers everything in A1's list, not only names. For compliance to correct and approve.

1. **Tell.** Whoever sees it sends the compliance owner the page's address, and **when they first noticed it**. Never the information itself, a copy or a screenshot.
2. **Decide.** Compliance decides whether it is patient information, whether anything must be kept first, and whether it counts as a breach. They approve the removal in their own records and give it a reference.
3. **Stop it coming back.** The information is in the app's *code*, so the next error would store it again. Turn the app off on the tracker's Apps page, or turn off the catcher in the app itself, until its team has changed the code. **The Apps page switch stops the app's reports in every environment**, not only the one with the problem. Don't revoke the key: that can't be undone. The old text stays in that repo's history, which is for its owner.
4. **Wait at least a minute, then check that nothing new arrived.** The receiver remembers a key for 30 seconds by default, 60 at most, and accepts reports for that long. A report in that time would bring the issue back after the delete.
5. **Find every copy.** The same code appears in other issues, and staging and production have separate ones. The admin searches the error type, task, route and frames **in every app and environment**, ignoring case, once for each way the code spells it. The search text is typed at a prompt, never on the command line, and is never logged. The result is issue IDs and counts, never the text.
6. **Delete.** The admin removes every matching issue under the one reference: its events first, then the issue. The database then removes its hourly counts, and keeps its alert rows without the issue. A dry run prints the counts first.
7. **Record, in the same transaction.** One audit row for each issue. If the row fails, that issue isn't deleted. **Never the information itself.** Audit rows are copied to storage that nobody can delete from for 6 years.
8. **Look for other copies.**

| Where | What happens |
|---|---|
| Other issues, in any app or environment | Steps 5 and 6 |
| Alert emails | Only if the error type was turned on. Deleted from the inbox by hand |
| Database backups | They expire by themselves, after the period in A20. Compliance accepts the wait. **After any restore, repeat every removal made since that backup**, using compliance's list (the runbook below) |
| The app's own logs | Its owner's job (H1) |
| The tracker's logs, audit log and exports | Nothing to do. They hold no report text, and step 9 proves it. Postgres's own log is the exception (H16): check it, and it expires after the period in A20 |

9. **Confirm.** A second person checks that each page gives 404. The admin **repeats the search in step 5, which must find nothing**. Then compliance closes the reference.

**The command (P2, accepted).** `manage.py remove_report` does the search, the dry run and the delete. Only an admin can run it. It isn't a button and no service has access to it.

- **It needs two roles in one transaction:** only cleanup may delete reports, and only screens may add this audit row. The existing grants look sufficient, but the admin's login must be a member of both (E3). A test must prove it with an admin who isn't a superuser.
- **Who:** the audit row takes the admin's own login, so a shared login would prove nothing.
- **What:** the audit table has no columns for the rest, so it goes in `action`, in a fixed format of at most 100 characters: `report.remove events=<count> reason=<code> ref=<reference>`. `object_id` is the issue's ID. The reason comes from a fixed list. The reference must match a strict pattern, such as `REM-2026-014`, with no free letters, so it can't hold a name.

### Restoring a backup

A restore brings back removed reports, revoked keys and old sessions, and can break the audit chain. So there is one runbook. **Every service stays stopped until step 6**, not only `jobs`: a new issue could take the ID of a removed one, and repeating that removal would delete the wrong issue.

1. **Record the restore point.** Download the export files and run step 6's `manage.py record_restore_point <folder> --expect-checksum <noted checksum>`. It moves the audit ID past every exported one and writes the audit row that lets `verify_audit_exports` accept the older files. It comes before everything else, because the next steps write audit rows too.
2. **Repeat the removals** made since the backup, by issue ID, from compliance's list.
3. **Revoke keys and turn off apps again**, from the exported audit rows, with an audit row for each. The last 25 hours or so may not have been exported (A19), so ask the admins about those.
4. **Empty the session table.** Everyone signs in again.
5. **Fix the pending alerts** (H40).
6. **Start the services.**
7. **After the next export, run `verify_audit_exports`.** It must pass and name the older files it accepted. Before that export, some rows aren't in the new chain yet.

### Rough phases

**9a, before step 10**

1. Checklist: one row for each component in system design section 6, with its evidence or a gap.
2. `remove_report` and its tests: the search, the two roles, the fixed `action` format.
3. The full fake-PHI run: catcher, database, Redis, screens, emails and every log, with planted values found in each place.
4. Security review of the whole code base: secrets in the repo and its history, dependency vulnerabilities, grants, headers.
5. Documents: the removal process, the restore runbook above, secret storage and rotation (E7), and who has access to what, by every route in A14. Also the document changes listed in section 7.
6. The approval meeting: A1 to A15, and A18 to A21.

**9b, on staging, with fake data**

7. Evidence: TLS on every hop (item 5), encryption at rest, network rules tested from both sides, log samples from CloudWatch and the load balancer.
8. Two rehearsals. First, the whole restore runbook, **to a point before the newest export**, or the broken chain wouldn't show. It checks the exports against the checksum kept elsewhere (H5). Then remove a planted report that appears in several issues and both environments.
9. Fix the gaps, then get the signature (A17).

### Done when

- every checklist row has evidence or an exception that compliance accepted in writing;
- the fake-PHI run finds nothing, and finds every planted value;
- one restore to before the newest export and one removal have been rehearsed on staging, with dates;
- A1 to A15 and A18 to A21 are answered, and the checklist is signed.

## 4. Step 10: staging and pilot

### First: what must be true before real reports arrive

All of it, for the first app and its first environment. **Items 1 to 15, 18 and 19 are checked on the production tracker itself, not only on staging.**

**Agreed**

1. The step 9 checklist is signed (A17), including the removal process.
2. Hosting is chosen, and every service used is covered by the BAA.
3. The retention periods are set, for reports, backups and logs, and the Object Lock decision is made.
4. Someone is named for database problems, even if only in working hours.

**Protected**

5. Every hop is encrypted: app to load balancer, load balancer to task, task to Postgres and Redis. Certificates are verified on all of them except load balancer to task, which compliance has accepted in writing (A18). Mail is checked when email is turned on (10b, phase 15).
6. Postgres and its backups are encrypted with our own key, and the export bucket **with a separate one**. The export job can only write, and only named roles can read. Very few people can delete the exports' key, and an alarm goes off when its deletion is scheduled.
7. Only the ingest address is reachable from outside. Postgres and Redis accept only our services.
8. In front of the receiver: a buffering proxy, a slow-client timeout, a per-IP limit and a `Host` check (E1, E2). The per-IP limit is above the combined peak of the known addresses, or exempts them, because AWS apps behind one NAT gateway share an address. **It answers 429 with `Retry-After`** (see "The per-IP limit" below). In front of the screens, before they open: a per-IP limit on `/sign-in/` and its callback (H31).
9. The roles were made from the runbook, with new passwords. `secure_database` has run since the last migration (E3, E4).
10. Logs, one by one:
    - Postgres's settings are in place (H16). Its log can still quote a value, so few people can read it and it expires.
    - The screens' load balancer keeps no access logs, or none for the callback's address if IT can do that. They record the address as sent, and AWS has no known option to leave out the query (H30).
    - nginx's access log is off and its error log limited. Its body buffer holds a full 32 KB report in memory, or it would write reports to a temporary file.
    - If a WAF is used, its request log is off, or leaves out query strings and the key header.
    - A sample of every other log holds no query string, key or stored value.

**Recoverable and watched**

11. A backup has been restored, and the time it took is written down.
12. The audit export has run, `verify_audit_exports` passes on the result, and the last checksum and ID are stored outside the bucket after each export (H5). **A production file's lock mode and date have been read back:** the writer sets no lock unless `AUDIT_EXPORT_LOCK_MODE` is set. Staging leaves it empty, so that fake data isn't locked for 6 years.
13. Every alarm in H22, H23 and E6 has been set off once on purpose, and reached a person. So have these: 5xx answers from the receiver, no healthy tasks, "rate limit store unavailable", requests blocked by the per-IP limit, disk space, a failed backup, certificates about to expire, and the exports' key (item 6). The mail alarms (H28, and `disabled` from `send_alerts`) wait for 10b, phase 15.
14. The cleanup dry run has been read (H24). The database holds no real reports yet, so it proves little. It is repeated before the first real deletion.

**Proven**

15. The deployed fake-PHI run (10a, phase 9) passes, CloudWatch and load balancer logs included. In production it uses one permanent test app. That app, its key and its audit rows stay for good.
16. A load test through the real load balancer holds 120 reports a second with nothing lost. It needs at least 6 keys, because each is limited to 20 a second, and an address that the per-IP limit exempts.
17. A deploy and a rollback have been done under load, with no report lost.

**Who can get in**

18. Sign-in works on production for each role in use, with the approved role map. Otherwise nobody can see a report, turn an app off or make the pilot's keys.
19. The access list (A14) matches the real permissions, including who can change production settings (H35).

Email isn't on the list. Without a mail server, alerts wait in the database and the issues are still on the screens. `send_alerts` then logs `disabled` on every run, so its alarm is muted until 10b, phase 15 turns email on.

**The per-IP limit.** The catcher drops a report on any 4xx except 401 and 429, and AWS WAF blocks with 403 by default. So a plain block would lose reports without a trace. I checked AWS's documentation on 22 December 2026: a WAF rate rule can block with a custom answer, 429 is a supported code, and any header except `content-type` can be added. So AWS WAF can send 429 with `Retry-After`.

- `Retry-After` is 60, the longest the catcher will wait. WAF can take a while to notice that the rate has fallen.
- **A 429 delays reports; it doesn't save them all.** Each report gets 3 attempts and the queue holds 100, so a long block still loses some. That is why the limit sits above the known peak and has an alarm.
- If IT chooses another tool, it must be shown to do the same first.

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
| Which people and tiers get which role; session limits (10b) | Team, compliance |
| How apps install the catcher (10b) | Team, IT |
| Redis hosting; mail service and inbox | IT, team |
| Pilot apps; do their staging reports go to production? | Team |

### How it might look

- **Services:** receiver, screens, `jobs`, `cleanup`, beat, and one-off tasks to migrate and then secure. One image, different commands.
- **A small nginx container beside each web task.** It would buffer requests, time out slow clients and end TLS inside the task, which covers E1 and part of item 5. It would run beside the screens too. gunicorn then listens on 127.0.0.1 only (H15). The alternative is to have gunicorn do TLS itself, and then nothing deals with slow clients.
- **Terraform:** separate state for the data (database, bucket, keys) and the services, so a routine deploy can't touch the database. Destroy protection on the data. Secret values never go in Terraform, because its state file would hold them.
- **I don't apply Terraform.** You or IT read the saved plan and apply it.
- **Deploys:** rolling, one service at a time (H22), with automatic rollback on failed health checks. Migrations must work with the old code too, because both run for a moment.

### Rough phases

**10a, staging, fake data only**

Staging's keys go only to the sample app, so no real app can report there.

1. A full plan, once the blocking questions are answered. Check the two pilots' Python and Django versions and worker type now: gevent, eventlet and uWSGI are untested (E9).
2. `/healthz` on the receiver (N1), production images pinned by digest (E5), and a tagged catcher release for the pilots (T15). If compliance wants client IPs stored (A12, H33) and step 8 is already built, a small screens change stores them, with a test that a forged header is ignored.
3. CI: the suites, an image build and a vulnerability scan. The frozen-network test may need its opt-out there.
4. Terraform: network and keys (a separate one for the exports), then the database (with `max_connections` of 200, H22) and Redis, then the bucket, then the cluster, secrets and one-off tasks. The rate limiter and the job queue need separate Redis database numbers. If ElastiCache is chosen, check first that the chosen setup allows a second one, or plan a second Redis.
5. The roles runbook, the first migration, `secure_database`, using the one-off tasks from phase 4.
6. Terraform: services, load balancers, proxy, limits (H15, H20, H21, H26, H27, H29, H31, H32), the load balancer's idle timeout (N2), and where TLS ends for the screens (H41).
7. Logs, alarms and watching:
   - every alarm in item 13 and its test, and where bounces go (H39);
   - a log of direct database logins, shells on the host or in a task, and reads of secrets (A14). It records who and when, not the query text, which could hold stored values;
   - after each export, the last checksum and ID are copied from its log line to a place outside the bucket (H5);
   - the restore test and `verify_audit_exports`, scheduled every quarter, with a named owner.
8. Identity sign-in on staging, with real roles.
9. The fake-PHI run on AWS. Step 5's version can't run there: it finds containers by their Compose label, reads Docker's logs and uses `development` keys over HTTP. This one deploys the sample app, uses HTTPS, and reads CloudWatch and the load balancer logs.
10. Backup, restore, rollback and load tests, and a recheck of the 100 ms Redis timeout (H18). This is where 9b happens.

**10b, production and the pilot**

11. Build production the same way, then go through the 19 items.
12. The first pilot app's staging environment. Watch it for two days.
13. Its production environment, then the second app.
14. Remove the Sentry SDK and DSN from each pilot app in the same change that adds the catcher. There is no BAA with Sentry, so the two shouldn't run together. If compliance had the DSNs turned off earlier (C13), this only removes the code. **Nothing at Sentry is deleted.**
15. Turn email on, before the pilot's second week. Check TLS to the mail server, confirm that a first email arrived (H39), set off the mail alarms and unmute them. The first run marks alerts older than 24 hours as not sent, so expect the `not_sent` alarm.
16. 1 to 2 weeks compared with CloudWatch. Each app's owner runs the saved query (A21), which returns only the time, exception class and count. Nobody copies log text into notes or prompts. Tune the rate limit, spike thresholds and email cap.
17. A short report, and your decision on step 11.

**Turning it off:** `OMNI_ERROR_ENABLED=false` stops one app. Revoking its key stops it from our side.

### Done when

- all 19 items are ticked with a date and a name;
- both pilots have run for at least a week, and every error that the saved query counts, and that the catcher can see, has a matching event or a known reason, such as a report still waiting when the app shut down;
- email is on, and its alarms have been set off;
- there is no unexplained 400, 401, 429 or scrubbed report, and no patient data;
- the apps are no slower than before;
- both pilots' code is free of Sentry.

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

1. The rest of the repo list, and a check of each one against the catcher's limits. The two pilots were checked in 10a.
2. The package index, and a one-page install guide with the pilot's lessons.
3. The apps one at a time, simplest first: key, catcher, Sentry out, one deliberate error in staging, then production. Two quiet days before the next.
4. A check of connections and database size after every few apps, against the budget (H36).
5. A sweep of every backend repo for Sentry code, packages, settings and DSNs. The frontend is left out: 11b takes Sentry out of it. **No Sentry project or account is closed, and nothing in it is deleted, until compliance has answered C13** and the frontend is done.
6. The handover: the runbooks, the checksum store, the quarterly restore test with its owner, and the second cleanup dry run (H24) if it is still to come.

**Done when**

- all 12 apps report, each with one deliberate error proven from raise to screen;
- the sweep finds no Sentry code, package or DSN in any backend;
- the runbooks and the repeating checks are handed to whoever is on call.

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

1. **A two-day trial:** Next.js errors raised on purpose, with fake data and sent nowhere, with and without source maps. It answers the question above and replaces the estimate below.
2. Report building and scrubbing in TypeScript, tested against the same fixtures as Python. No other packages.
3. Sending: queue, retries, 401 and 429 handling, as the contract says.
4. Server-side errors. **Before the first real report**, its fake-PHI tests pass, free-text error names included, and compliance signs an addition to the checklist (A22). Then a pilot. **It can stop here and still be useful.**
5. The browser route: signed-in people only, a limit per session and a size limit. It trusts nothing it receives.
6. Browser errors with source maps, then a pilot.
7. `@sentry/nextjs` out, and a final sweep of every repo, the frontend included. Once compliance has answered C13, close the Sentry projects as they direct.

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

**My recommendation:** keep 10 to 14 weeks as the promise for the 12 backends. Give the JavaScript catcher its own date after phase 1. Until it is done the frontend has `@sentry/nextjs` or nothing. With no BAA, I'd choose nothing. Compliance is asked now (C13).

## 6. Skill advice: used and rejected

All four are installed. They are advice, and our documents win.

| Skill | Used | Rejected, and why |
|---|---|---|
| **deployment-patterns** | Readiness checklist, health checks, rollback rehearsal, images pinned and run as non-root | Blue-green and canary: both run extra copies, and the connection budget allows one service at a time. A detailed health page: it would describe our insides to strangers. A database check in the health check (N1) |
| **terraform-patterns** | Separate state, destroy protection, no secrets in state, a person applies the saved plan | Its folder layout: `cha-platform-infra` has its own. Its RDS example: RDS is ruled out |
| **hipaa-compliance** | BAA before any service, minimum necessary, audited reads, compliance as the approver | Its healthcare reviewer agent: you asked for no subagents. Worth considering for 9a |
| **security-review** | Secrets in git history, dependency scan, limits on public addresses, checks before release | Row-level security, wallets, file uploads: we have none. Rate limits inside every endpoint: the screens' limit is at the load balancer |

## 7. New choices this outline raises

You have accepted all five. They aren't in the tables below, which cover steps 5 to 8 and questions for others.

| # | Choice | Accepted |
|---|---|---|
| P1 | Split step 9 into 9a and 9b | Split |
| P2 | `remove_report` as a tested command, or SQL by hand | The command |
| P3 | `/healthz` on the receiver | Yes, in 10a |
| P4 | nginx beside the web tasks | Yes, unless IT already has such a proxy |
| P5 | The JavaScript catcher gets its own date | Yes, after its two-day trial |

### Document changes

Listed here only. They are made in 9a, phase 5, unless the table says otherwise. Approving the full step 9 plan covers them.

| Document | Change |
|---|---|
| `system-design.md` 6 | The "Known gap" row uses the contract's whole list (A1) |
| `system-design.md` 6 | The JavaScript catcher's row says that compliance approves it in 11b, before its first real report (A22) |
| `build-plan.md` | Sentry may be turned off before step 10, once compliance agrees (C13) |
| Step 8's plan | Client IP code in 8a, only if compliance answers before 8a is built (C8) |

## 8. Decisions and open questions

### Decisions needed from you, steps 5 to 8

**You have accepted all 42 decisions, and step 5's 7 conflict proposals.** Step 6 was approved "as a document only", so its decisions are accepted but building it isn't. Two smaller things are still open. They are listed first, with two you have since settled.

| Step | # | Decision | Status |
|---|---|---|---|
| 6, 7, 8 | – | Permission to start building each step | **Open.** Step 5 comes first: its phase 1 is done |
| 6, 7, 8 | – | The changes to `system-design.md`, `build-plan.md` and other documents that each plan lists "once you approve" | Settled: approving a plan covers the document changes it lists. You see them in each docs commit |
| 7 | – | Should emails also name the environment, or the alert kind? | Settled: no to both |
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
| 7 | D5 | Over 30 an hour: new issues wait for a free slot, up to 24 hours, and apps take turns; regressions and spikes are stored, not sent | Accepted **with your change** |
| 7 | D6 | No email for an issue already closed | Accepted |
| 7 | D7 | Plain SMTP | Accepted |
| 7 | D8 | `aiosmtpd`, for tests only | Accepted |
| 8 | D1 | Screens in this repo, as their own service | Accepted |
| 8 | D2 | 8a reads, 8b changes | Accepted |
| 8 | D3 | A `tracker/screens/` app | Accepted |
| 8 | D4 | Sign-in built last in 8a | Accepted |
| 8 | D5 | No development login | Accepted |
| 8 | D6 | Roles from Identity's claim, through a required map | Accepted |
| 8 | D7 | A rule's new numbers, and an app's on/off value, go in the audit row | Accepted |
| 8 | D8 | Alert history for Viewer, Developer and Admin | Accepted |
| 8 | D9 | One small JavaScript file | Accepted |
| 8 | D10 | One dark theme with corrected contrast | Accepted |
| 8 | D11 | Admins can add, rename the display name of, and turn off apps | Accepted |
| 8 | D12 | At most 4 connections per screens task | Accepted |
| 8 | D13 | New packages for sign-in, static files and browser tests | Accepted |
| 8 | D14 | The session table and its grant | Accepted |

Your six review changes to step 8, and fixes M1 to M4, are in the plan. If a phase needs a grant or migration beyond these, I stop and ask.

### Questions for others

**Ask these seven first,** in this order. The first can't wait. The others take longest to answer, or the most work waits for them.

1. **C13** Sentry: it may be receiving patient data today. **Nothing is deleted and no account is closed until compliance answers.**
2. **I1** BAA coverage: it limits every other hosting answer.
3. **T1** Why RDS was rejected: it decides the database, and with it most of 10a.
4. **T2** The list of apps and where each runs: it decides the public address, the pilots and all of step 11.
5. **C1** Retention and **C2** Object Lock: one meeting, and C2 can't be undone.
6. **I2** Identity registration: another team's queue, needed for sign-in on staging and production.
7. **I3** How `cha-platform-infra` works and who applies changes.

| # | Question | Recommendation | Blocks | Ask |
|---|---|---|---|---|
| | **Team** | | | |
| T1 | Why was RDS rejected, does that rule out Aurora, and where does Postgres live? | Our own EC2 instance (option C), unless the reason doesn't apply to Aurora | All of 10a after planning | **First (3)** |
| T2 | The 12 repos: owner, AWS or Railway, versions, worker type. Are the frontend and the Omni Sentry App among them? | A one-page list | The public address; 10b; 11a | **First (4)** |
| T3 | How much data may we lose, how long may it be down, and who is on call? | One zone with tested restores; working hours | Hosting; item 4 | Second |
| T4 | Is the receiver its own service, or inside the Omni Sentry App? | Its own service | 10a services | Second |
| T5 | Which two pilots? | Data Crunch and Smart Route | 10b | Second |
| T6 | Do apps' staging reports go to the production tracker? | Yes, with alerts for production only | 10b keys | Second |
| T7 | The shared inbox address | One address the whole dev team reads | Turning email on | Second |
| T8 | Which people get which role (with compliance)? | As in A8 | Opening the screens; 10b (item 18) | Second |
| T9 | Who runs a removal, and who stands in? | Two named admins | 9a sign-off | Second |
| T10 | Expected reports a day, and how big is a bad day? | Plan for 100,000 a day | Database size; load test | Second |
| T11 | Rate limit, burst, letting reports through if Redis is down, 30-second key cache, key format | Keep as built; tune in the pilot | Nothing | Later |
| T12 | Spike thresholds, cooldowns and the cap of 30 emails an hour | Keep the defaults; tune in the pilot | Nothing | Later |
| T13 | Any objection to HTTPS with keep-alive, or to plain Django pages? | No. The first is built and the second is planned | Nothing | Later |
| T14 | Split the events table by time? | No, unless cleanup logs `incomplete` | Nothing | Later |
| T15 | How do apps install the catcher (with IT)? | A git tag for the pilots, a private index after | 10b, then 11a | Second |
| T16 | JavaScript: server-side errors first? Where does the frontend run, and where may source maps be kept? | Server-side first; maps on its own server | 11b | Later |
| | **IT** | | | |
| I1 | Which AWS services does the BAA cover, and which mail service? | Confirm in writing: EC2, EBS, ECS, Fargate, S3, KMS, ElastiCache, CloudWatch, load balancer, WAF, mail | All of step 10 | **First (2)** |
| I2 | Register the tracker with Identity for staging and production. Is it OIDC, are `sub`, `name` and `tier` always sent, and can it send groups? | OIDC, as the Omni Sentry App does; groups if possible | Sign-in on staging; 10b (item 18) | **First (6)** |
| I3 | `cha-platform-infra`: conventions, network layout, who reviews and applies? Is there a Postgres or a pattern to reuse? | Follow what is there; IT applies | 10a Terraform | **First (7)** |
| I4 | May the receiver have a public address, or only for known addresses? Does Railway offer fixed ones? (with compliance) | Public, one URL only | 10a network | Second |
| I5 | Which per-IP limit or WAF, and is there already a buffering proxy? | A WAF rate rule that answers 429 with `Retry-After`, set above the known peak, plus nginx beside each task | Item 8 | Second |
| I6 | Can the load balancer's idle timeout be set to 31 to 34 seconds? | Yes, 32 (N2) | 10a services | Second |
| I7 | KMS keys: who manages them? Who issues certificates for Postgres and between services? | Two keys of our own, one of them only for the audit exports, with very few people able to delete it; IT's internal CA if there is one | Items 5 and 6 | Second |
| I8 | What exists for backups: vaults, locked storage, restore drills? Can the period be shortened later? Where can a restore test hold real data? | Reuse it if its period fits A20. A restore test each quarter, in a closed-off place inside production that only the named admins can reach, with the copy destroyed afterwards | Items 3 and 11 | Second |
| I9 | Which mail service? | Whatever IT already runs under the BAA | Turning email on | Second |
| I10 | Redis: ElastiCache or a container? If ElastiCache, does the setup we'd use allow a second database number? | ElastiCache, with a second small one if it doesn't | 10a data | Second |
| I11 | Screens: internal network only, or public behind Identity? | Internal, if staff have a VPN | 10a network | Second |
| I12 | Which CI and container registry may we use? | Whatever the other repos use | 10a phase 3 | Second |
| I13 | Does Identity enforce MFA, and can it ask for a password again? | Yes to both | A10 | Second |
| I14 | Should HSTS cover all Omni subdomains? | Not from this app | Nothing | Later |
| I15 | Are there savings plans that change the costs? | Ask with T1 | Nothing | Later |
| | **Compliance** | | | |
| C1 | How long do we keep error reports, hourly counts, the alert log, backups and logs? | 90 days for reports, 13 months for the next two, 35 days for backups and 90 for logs (A20) | Cleanup in production; item 3 | **First (5)** |
| C2 | Object Lock in compliance mode for 6 years? | Yes, after a short test | The audit bucket | **First (5)** |
| C3 | Is the removal process right, and who approves a removal? | As in section 3 | The signature | Second |
| C4 | Is the scrubbing gap acceptable: the contract's whole list (A1), not only names in code? | Yes, in writing | The signature | Second |
| C5 | Is a public address for reports acceptable? | Yes (A6) | I4 | Second |
| C6 | Session limits, silent sign-in, and up to 8 hours to lose access | As in A9 to A11 | Opening the screens; 10b | Second |
| C7 | Which tiers get which role? | As in A8 | Opening the screens; 10b (item 18) | Second |
| C8 | Store client IPs in the audit log? | Yes | Nothing. The column exists, but filling it needs a small screens change: in 8a if you answer before it is built, otherwise in 10a | Second |
| C9 | What the audit log leaves out, and every way to read reports without the screens | As in A13 and A14 | The signature | Second |
| C10 | Who owns patient data in the apps' own logs, and may those owners run the pilot's saved query? | Each app's owner; outside this project. Yes to the query (A21) | The signature | Second |
| C11 | May emails show the error type? The alert kind isn't asked: you decided that it stays off | No | Nothing. It is off | Later |
| C12 | Browser errors through our own server (A16), and the JavaScript catcher's addition to the checklist (A22)? | Yes to both | 11b | Later |
| C13 | **Should the Sentry DSNs in the two pilots and the frontend be turned off now, before the catcher is ready?** There is no BAA, and I don't know whether the DSNs are live or whether patient data ever reached Sentry. And what must happen to the data Sentry already holds? | Yes, turn them off now. **Delete nothing and close no account until compliance answers**: they may need the data to decide whether there was a breach. Ask also whether Sentry deletes old data by itself, and how soon | Nothing here, but the risk exists today | **First (1)** |
| C14 | Who is the compliance owner? | One named person, with a stand-in | 9a | Second |
| C15 | Does the checklist count as the HIPAA risk analysis, or is that a separate document? | Compliance decides | The signature | Second |
| C16 | Who reviews the audit log, and how often? | An Auditor, each month | The signature | Second |
| C17 | Are two technical limits acceptable: the load balancer doesn't check our tasks' certificates, and a restore can lose up to about 25 hours of audit rows? | Yes, in writing (A18, A19) | The signature | Second |
