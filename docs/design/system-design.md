# Omni Error Tracker: system design (steps 3–12)

Status: proposed
Date: 2026-12-18
Scope: steps 3 to 12 of [the build plan](../build-plan.md).

Fixed inputs. These are built and reviewed, and this document doesn't change them:

- The v1 report contract: [contract/README.md](../../contract/README.md).
- The Python catcher: [catcher/README.md](../../catcher/README.md).
- Postgres as the database, and HTTPS (HTTP/1.1, TLS 1.2+) with keep-alive as the protocol.

Where Postgres is hosted is still open. See [../decisions/postgres-hosting.md](../decisions/postgres-hosting.md). This design must work under any of its viable options: A (ECS + EBS), C (EC2), D (Aurora) or E (shared Omni instance). It depends only on core Postgres features.

Anything marked **proposal** needs team approval. Facts about Omni's infrastructure (cha-platform-infra, Identity, existing services) are not known here, so they appear as open decisions in section 9.

### First open decision: where apps run, and how they reach the receiver

Not every app runs on AWS: some run on Railway. Which ones is not yet listed. An internal ALB inside the AWS VPC can't be reached from Railway, so this decision shapes the receiver's endpoint and is needed before step 4.

| Option | What it means |
|---|---|
| **Public receiver endpoint (proposal)** | An internet-facing ALB serving only the ingest URL, with TLS 1.2+, per-key auth and rate limits, and optionally AWS WAF. Railway and AWS apps use the same URL. The screens stay private |
| Allow-listed public endpoint | As above, but only Railway's static outbound IPs (if the plan provides them) and AWS NAT addresses may connect. Fewer exposed paths, more to maintain |
| Private network link | A VPN or private tunnel from Railway into the VPC, keeping the ALB internal. Most work, and depends on what Railway supports |
| Move those apps to AWS | Keeps everything internal, but is outside this project's scope |

The catcher needs no change for any option: it only needs a reachable HTTPS origin in `OMNI_ERROR_URL`. Reports are designed to carry no PHI, though names in code are a known gap (section 6), and they travel encrypted. Compliance should confirm that a public ingest endpoint is acceptable. The rest of this document calls it "the receiver's ALB", which may be internal or public.

---

## 1. System overview

The Python catcher runs inside every Django app and Celery worker. It sends v1 reports over HTTPS to the receiver. In the local end-to-end run, the catcher uses HTTP only because the environment is `development` and the address is private. Staging and production refuse anything but HTTPS. The receiver checks the key, validates and scrubs the report, and saves it in one Postgres transaction. Celery jobs roll up counts, detect spikes, send alerts, clean up old reports and export the audit log. Staff sign in through Identity to use the screens. Every view and change they make is written to the audit log.

```mermaid
flowchart LR
  subgraph APPS["Apps on AWS ECS or Railway (12 backend repos)"]
    DJ["Django web<br/>+ Python catcher"]
    CEL["Celery workers<br/>+ Python catcher"]
  end
  subgraph FE["Next.js frontend (step 11)"]
    BR["Browser code"]
    NX["Next.js server route<br/>+ JS catcher (holds key)"]
  end
  subgraph TRK["Tracker ECS services"]
    ALB["Receiver ALB<br/>internal or public: OPEN<br/>HTTPS, keep-alive"]
    RCV["Receiver<br/>OPEN (step 0): own service<br/>or inside Omni Sentry App"]
    WEB["Screens<br/>Django templates"]
    WK["Celery worker"]
    BEAT["Celery beat<br/>(exactly 1 task)"]
    MIG["Migrations<br/>(one-off task)"]
  end
  subgraph DATA["AWS data services"]
    PG[("Postgres<br/>hosting OPEN: A, C, D or E")]
    RD[("Redis<br/>ElastiCache or container")]
    S3[("S3 audit exports<br/>Object Lock, 6 years")]
  end
  IDP["Omni Identity<br/>(sign-in, protocol TBD)"]
  STAFF["Staff browser"]
  MAIL["Mail service (TBD)"]
  INBOX["Shared dev-team inbox"]

  DJ -- "v1 report + key" --> ALB
  CEL -- "v1 report + key" --> ALB
  BR -- "same-origin POST, no key" --> NX
  NX -- "v1 report + key" --> ALB
  ALB --> RCV
  RCV -- "one transaction" --> PG
  RCV -- "rate-limit counters" --> RD
  STAFF -- "HTTPS" --> WEB
  WEB -- "sign-in" --> IDP
  WEB --> PG
  BEAT -- "schedules" --> RD
  RD --> WK
  WK --> PG
  WK -- "app, error type, link" --> MAIL
  MAIL --> INBOX
  WK -- "daily audit export" --> S3
  MIG --> PG
```

**Proposal:** build one Django codebase with two entry points. The receiver serves only the ingest URL. The screens serve only the UI. Both use the same models and migrations. This works whichever way the placement question (section 9) is settled. If the receiver goes inside the Omni Sentry App, only the ECS service layout changes, not the code.

The tracker doesn't install its own catcher. Its errors go to CloudWatch Logs as fixed text. A broken receiver must never report to itself.

---

## 2. Database schema (step 3)

> **Built in step 3** (branch `step-3-schema`): see `tracker/README.md` and `docs/plans/step-3.md`. Differences from this section: `apps` also has `app_mismatch_count`; Django's user and session tables wait for step 8, and "who" columns hold the Identity subject as text; the receiver may read only the event columns its duplicate check needs.

All times are UTC. Retention uses `received_at` (the receiver's clock), never the sender's `timestamp`, as the contract requires. Django's own tables for users, groups and sessions sit alongside these.

### Tables

| Table | Key columns | Constraints and indexes |
|---|---|---|
| **apps** | id; `name` (contract format); display name; active; `scrubbed_count`; `invalid_report_count`; created_at | Unique `name`. Both counters are non-negative and only ever incremented. No job or screen lowers them |
| **app_keys** | id; app; `environment`; `key_hash`; short non-secret prefix for display; created_at and created_by; revoked_at and revoked_by | Unique `key_hash`. Check `environment` ∈ {production, staging, development}. Index (app, environment). Never deleted, only revoked |
| **issues** | id; app; environment; `fingerprint` (`v1:` + hex); `error_type` (scrubbed); `status` (unresolved, resolved, ignored); first_seen and last_seen (receiver time); `event_count`; resolved_at and resolved_by; regressed_at | **Unique (app, environment, fingerprint).** Index (app, environment, status, last_seen); index (last_seen) |
| **events** | id; `issue` (required); app; environment; `event_id` (nullable UUID); task; route; frames (JSON array, at most 50); `timestamp` (sender); `received_at`; `scrubbed` | **Unique (app, environment, event_id) where event_id is present.** Foreign key to issues, not nullable, and deletion of an issue that still has events is blocked. Index (issue, received_at); index (received_at) for cleanup |
| **issue_hourly_counts** | issue; `hour` (start of a UTC hour); `count` | Unique (issue, hour). Index (hour) |
| **alert_rules** | id; `kind` (new_issue, regression, spike); app (empty = all apps); environment (default production); enabled; spike multiplier and minimum count; cooldown hours; updated_at and updated_by | Check that `kind` is in the allowed set and thresholds are positive |
| **alert_log** | id; issue; rule; `kind`; `window_start`; status (pending, sent, failed, suppressed); attempts; created_at and sent_at | Unique (issue, kind, window_start), so two workers can't send the same alert twice. Index (created_at) |
| **audit_log** | id (increasing); occurred_at; actor (Identity subject ID and display name at the time); actor role; `action`; `object_type`; `object_id` (plain text, **no foreign key**); outcome (allowed, denied); request ID; client IP (**proposal**) | Index (occurred_at); index (actor, occurred_at); index (object_type, object_id) |
| **audit_exports** (**proposal**) | id; first and last audit ID covered; S3 object name; row count; checksum; exported_at | Unique first audit ID. Lets the export job resume and lets the restore test check each export |

### Decisions inside the schema

- **Keys live in a separate `app_keys` table, not on `apps`.** Each key belongs to one app in one environment. An app can have several live keys at once, which allows rotation without downtime. Revoking a key sets `revoked_at` and keeps the row for the audit trail.
- **Hashing keys.** The tracker generates keys with high entropy, so a fast keyed hash (an HMAC with a server-side secret) is enough. A slow password hash would add cost to every report for no benefit. The plain key is shown once at creation and never stored.
- **Malformed key (proposal).** Issued keys have one fixed format: a short prefix plus random URL-safe characters. Anything that doesn't match it is "malformed" and gets 401 without a database lookup. This is narrower than the catcher's 1–256 visible ASCII check, which is safe: anything the receiver calls malformed is still a 401.
- **Events don't repeat `error_type`.** The fingerprint already includes it, so the issue's copy is the same. Events keep what varies: task, route, frames (with line numbers), timestamps and the scrubbed flag. Frames are stored as JSON because they are read only on the issue detail page.
- **Events store nothing outside the contract.** No sender IP, headers or key.
- **The receiver doesn't write `issue_hourly_counts`.** A Celery job builds them (section 4). This keeps a frequently updated row out of the receiver's transaction.
- **The audit log has no foreign keys**, so deleting an issue or a key can never remove or change audit rows.
- **`invalid_report_count`** (build plan step 4) is incremented when a report from a valid key gets 400 `invalid_report`. **Proposal:** also count `app_mismatch` in a second counter, because it also points to a misconfigured catcher.

### Retention (periods are proposals until compliance decides)

| Data | Rule |
|---|---|
| events | Deleted when `received_at` is older than the event retention period. Planning assumption: 90 days, from the hosting document. The period itself is an open step 0 decision |
| issues | Deleted once they have no events left and `last_seen` is older than the retention period. An old resolved or ignored error that comes back after that is treated as a new issue |
| issue_hourly_counts | 13 months (**proposal**). Holds only IDs and counts |
| alert_log | 13 months (**proposal**) |
| apps, `scrubbed_count`, `invalid_report_count` | Never reduced by cleanup |
| app_keys | Kept. Revoked, never deleted |
| audit_log | 6 years minimum. Never deleted by any job. See below |

### Keeping the audit log for 6 years

- **In the database.** The audit log stays in the database for the screens. The receiver, screens and Celery roles can only insert and read audit rows. No app or cleanup role can update or delete them. A database rule also refuses updates and deletes (**proposal**). Changing that rule needs the migration role and a reviewed migration.
- **Outside the database.** A daily export goes to S3 with Object Lock in compliance mode, as set out in [postgres-hosting.md section 5](../decisions/postgres-hosting.md). It uses an open format, a customer managed KMS key, a write-only role for the export job and a scheduled restore test. Compliance must approve Object Lock before it is turned on.
- **Optional (proposal).** Each export records a checksum of the previous one, so a gap or a changed file can be detected.

**Step 3 tests:** migrations run forward and back. The constraints block bad data: an event with no issue, a duplicate issue fingerprint, a duplicate `(app, environment, event_id)`, a bad environment, and an update or delete on the audit log by the app role.

---

## 3. Receiver (step 4)

**Built in step 4.** The code is in `tracker/receiver/` (see `tracker/README.md`), the plan is `docs/plans/step-4.md`, and the local measurements are in `docs/decisions/receiver-load-test/`. The proposals below are settings with these defaults. Placement and public versus internal access are still open, and the code doesn't depend on either. The build added two points:

- the receiver needs a threaded gunicorn worker to keep connections alive, and each thread counts in the connection budget;
- gunicorn answers a non-numeric `Content-Length` itself;
- gunicorn can't time out slow clients, and the receiver can't rate-limit keys that don't exist. Before any public endpoint, step 10 needs a buffering proxy that times out slow clients, plus a per-IP limit or WAF (team question 1.4).

### Where it runs

There are two options, and the choice is an open step 0 decision. Either it gets its own ECS service, or it runs inside the Omni Sentry App.

**Proposal:** its own ECS Fargate service behind its own ALB (internal or public, per the first open decision at the top), built from the shared codebase. Reasons:

- It scales on its own.
- An error storm can't slow the screens.
- Its attack surface is one URL.

The ALB ends HTTPS with an ACM certificate and passes traffic to the tasks over HTTPS (**proposal**, for TLS everywhere). Its idle timeout must be over 30 seconds, because the catcher reuses a connection for up to 30 idle seconds. The ALB also holds the many long-lived catcher connections, so receiver tasks stay simple.

### Request handling, in the contract's order

1. **Key.** Read `X-Omni-Error-Key`. A missing or malformed key gets 401 straight away, without the database. Otherwise, hash it and look it up by hash. Compare in constant time, and treat a revoked or unknown key as 401. Every 401 has the same body. **Proposal:** cache successful lookups in each process for at most 30 seconds, so a revoked key stops working within 30 seconds. If the lookup can't reach the database, answer 503, never 401.
2. **Rate limit**, per key, with counters in Redis. On 429, set `Retry-After` to the seconds left in the window, kept between 1 and 60. **Proposal:** 20 reports a second per key, with bursts up to 200, tuned during the pilot. If Redis is down, let reports through and log one warning a minute, because Postgres and the 503 path still protect the system.
3. **Content-Length** missing, invalid or chunked: 400. Over 32,768: 413, without reading the body.
4. **Content type**, then **strict JSON**, then **schema and impossible dates**, then **app and environment against the key**. These use the contract's own `protocol.json` and `report.schema.json`, read from `contract/v1/` and never retyped. A 400 `invalid_report` adds 1 to the app's `invalid_report_count` in its own short statement. If that update fails, the answer is still 400, and the failure is logged.
5. **Second scrub** with the contract's rules. If anything changes, mark the report scrubbed.
6. **Fingerprint**, as the contract defines it, computed after scrubbing.
7. **One transaction**, below.

### The transaction

Rows are always locked in the same order, the issue and then the app, to avoid deadlocks.

1. **Find or create the issue.** Insert it if absent, relying on the unique (app, environment, fingerprint) constraint. If another request created it at the same moment, read and lock the existing row instead of failing.
2. **Insert the event.** If an event with the same (app, environment, event_id) already exists, skip the insert instead of raising an error. If no row was inserted, the report is a duplicate: roll back the whole transaction and answer 202. Nothing is stored or counted, and `scrubbed_count` isn't touched.
3. **Update the issue:** `event_count` + 1 and `last_seen`. If the issue was **resolved**, set it back to unresolved and stamp `regressed_at`. An **ignored** issue stays ignored.
4. **If the report was scrubbed**, add 1 to the app's `scrubbed_count`.
5. **Commit and answer 202.**

New-issue and regression alerts are not queued from here. The alert job finds them (section 4), so Redis is never on the receiver's write path.

**Database unavailable.** A failed connection, a statement timeout or a failover answers 503 `unavailable`. **Proposal:** a statement timeout of about 3 seconds, so the receiver answers within the catcher's 10-second limit per attempt.

### Logging

The receiver logs only:

- the response code;
- the key's ID (never the key);
- the app name from the key;
- latency;
- a request ID.

It never logs a submitted value, a field name, a validator message, a header value or the body. Django's debug pages and error emails are off, and unexpected exceptions are logged as fixed text with the exception class only.

### Scaling

- Tasks are stateless. **Proposal:** at least 2 tasks across 2 AZs, with ECS scaling on request count or CPU.
- **Connection budget (proposal).** Each receiver task runs a few gunicorn workers, each holding one persistent database connection. For example: receiver 6 tasks × 3 = 18, screens 2 × 3 = 6, Celery 2 × 4 = 8, plus beat, migrations and admin, about 40 in all. That must stay well under the database's limit, which depends on the hosting option. Add PgBouncer only if the budget is exceeded.
- **Load test:** reuse the step 0 benchmark script at the high-volume peak from the hosting document (about 120 writes a second) and during a simulated storm on one issue. Check latency, lock waits on the issue row and that no events are lost.

**Step 4 tests:** every step 1 fixture and HTTP case; missing, wrong, malformed and revoked keys; database down (503, never 401); concurrency (many identical reports at once give exactly one issue, and identical `event_id`s give one event); scrubbed reports counted once; and fake-PHI fixtures checked against the database and logs.

---

## 4. Background jobs (step 6) and alerts (step 7)

### Celery schedules (proposal)

| Job | Schedule | What it does |
|---|---|---|
| Hourly rollup | Every 5 min | Recomputes the current and previous hour for each active issue from events, replacing the stored values. Safe to run twice |
| Alert check | Every 1 min | Finds new issues and regressions with no alert yet, applies rules and cooldown, and queues emails |
| Spike detection | Every 10 min, after the rollup | Applies the spike rule below |
| Send email | Queued by the alert jobs | Sends one alert. Retries with backoff and records the result in `alert_log` |
| Retention cleanup | Daily, off-peak | Deletes expired events in batches (for example 5,000 rows, with short pauses), then empty expired issues, then old hourly counts and old `alert_log` rows. It never touches `audit_log`, `app_keys` or the app counters |
| Audit export | Daily | Exports new audit rows to S3 (Object Lock), records them in `audit_exports` and checks the row count |

- **Messages carry IDs only.** Celery messages contain only IDs. No report content passes through Redis.
- **Cleanup has limited rights.** Cleanup runs under a database role with delete rights only on events, issues, hourly counts and `alert_log`, and no rights at all on `audit_log`. The database enforces the 6-year rule even if the code is wrong.
- **Failures raise operations alarms.** A failed export or cleanup raises a CloudWatch alarm for operations. It is not an error alert email.
- **Partitioning.** If volume heads towards the high case, consider time-partitioning events, as the hosting document notes.

### Spike rule (proposal)

For each unresolved issue in production, with default thresholds held in `alert_rules`:

> Spike if the issue's events in the **last 60 minutes ≥ 20** and **≥ 5 times** the median hourly count for the **same UTC hour on the previous 7 days**. Days with no events count as 0.

- The last 60 minutes are counted from events, using the (issue, received_at) index. The baseline comes from `issue_hourly_counts`.
- Issues less than 24 hours old are skipped, because they have already had a new-issue alert.
- An app-wide spike rule (many issues at once) is left for later.

### Cooldown (proposal)

| Kind | Limit |
|---|---|
| New issue | Once per issue, ever |
| Regression | At most once per issue per 24 hours |
| Spike | At most once per issue per 6 hours |
| Global cap | At most 30 alert emails per hour to the inbox. Further alerts are stored as `suppressed` in `alert_log` and shown on the screens |

The unique (issue, kind, window_start) constraint on `alert_log` ensures that two workers can't send the same alert.

### Alert content

- **Content.** Only the app, the error type and a link to the issue page, which requires sign-in. The link carries only the issue's ID.
- **Never in an alert.** Route, frames, task, line numbers, counts from reports or environment details.
- **Open decision.** The build plan proposes dropping `error_type` and sending the app, environment and link instead, because class names can contain PHI.
- **Also to confirm.** The subject needs the alert kind (new, regression, spike), which isn't report data. Confirm with compliance.
- **Delivery.** Alerts go to the one shared dev-team inbox, through a mail service that is still to be chosen (section 9), using TLS to the mail service.
- **Environments.** By default, alerts are for production only.

**Steps 6 and 7 tests:**

- Tests with a controlled clock check:
  - the cleanup scope;
  - that the audit log and counters survive cleanup;
  - that the cleanup role is refused on the audit log;
  - the spike rule's edge cases.
- Email tests use Django's test email backend. They assert that only the allowed fields appear, that cooldown and the global cap hold, and that fake-PHI never reaches an email.

---

## 5. Screens and access (step 8)

**Technology.** Plain server-rendered Django templates with minimal JavaScript and no HTMX (**proposal**). This is an open step 0 question. There are no third-party scripts, fonts or CDNs.

### Pages

| Page | Contents |
|---|---|
| Issue list | Filters: app, environment, status, time range. Shows error type, counts, first and last seen |
| Issue detail | Hourly chart, recent events with route, task, frames and scrubbed flag; resolve, ignore and reopen |
| Per-app view | Issue totals, `scrubbed_count`, `invalid_report_count`, keys (prefix only) |
| Key management | Create a key (shown once), revoke a key |
| Alert rules | Edit thresholds, cooldowns, on and off; view `alert_log` |
| Audit log viewer | Search by actor, action, object and time; read-only |

### Sign-in and roles

- **Sign-in.** Through Omni Identity only. The protocol (OIDC or SAML) is unknown and is an open decision. There are no local passwords.
- **Roles (proposal).** Roles come from Identity groups if Identity provides them. Otherwise, admins assign them in the tracker. Everything is denied unless a role allows it.

| Role | Can |
|---|---|
| Viewer | See issue list, issue detail and per-app view |
| Developer | Viewer, plus resolve, ignore and reopen |
| Admin | Developer, plus keys, alert rules and role assignment |
| Auditor | Audit log viewer, and read-only issue pages |

### Audit logging

- **What is logged:**
  - every page view, including list filters, which are app, environment and status only;
  - every change;
  - sign-in, sign-out and failed sign-in;
  - every denied request;
  - views of the audit log itself.
- **What each row holds.** Who, when, what action, which object type and ID, and the outcome. It needs no report contents.
- **When it is written (proposal).** A change and its audit row are written in one transaction. View rows are written before the page is returned. If the audit write fails, the request fails. Access is never allowed without a record.

### Sessions (proposal)

- Cookies: Secure, HttpOnly, SameSite=Lax.
- CSRF protection on.
- A strict Content Security Policy.
- A 15-minute idle timeout (HIPAA automatic logoff) and an 8-hour maximum session.
- Sessions stored in the database.
- Whether the screens are reachable only from the internal network or VPN is an IT decision.

**Step 8 tests:** each role against each page and action (no access is blocked); every view, change and denial writes exactly one audit row; a failed audit write blocks the request.

---

## 6. Security and HIPAA (step 9)

| Component | Controls to check | Evidence |
|---|---|---|
| Catcher (Python, fixed) | v1 fields only; scrubs before sending; TLS 1.2+; key from environment variables | Step 2 tests, TLS included; step 5 fake-PHI run against the real receiver, over HTTP (its limits: e2e/README.md) |
| JS catcher (step 11) | Same v1 contract; no key in the browser; no messages, URLs or session data | Its own fake-PHI tests |
| Receiver | TLS at ALB and to tasks; key hashed, constant-time compare; uniform 401; rate limit; second scrub; logs without values; least-privilege DB role | Step 4 tests, log review |
| Postgres | KMS encryption at rest; TLS with verification; security group only from tracker services; separate roles (receiver, screens, Celery, cleanup, migration, read-only); no audit update or delete | Hosting option checklist from postgres-hosting.md |
| Redis | Encryption in transit and at rest where hosting allows; AUTH; private subnets only; holds only counters and ID-only messages | Configuration review |
| Celery jobs | ID-only messages; cleanup role can't touch the audit log | Step 6 tests |
| Screens | Identity sign-in; roles; audit of every view and change; session timeouts; CSRF; CSP | Step 8 tests |
| Email | Only app, error type (if kept) and link; TLS to mail service; one inbox | Step 7 tests, sample emails |
| Terraform and AWS | Private subnets; least-privilege IAM per ECS service; secrets in Secrets Manager or SSM; customer managed KMS keys; services covered by the AWS BAA | IT review |
| Backups and exports | Backups per hosting option; quarterly restore test; Object Lock export with restore test | Restore drill records |
| Logs (CloudWatch, ALB) | No submitted values, keys or bodies; retention set; access limited | Log sampling with fake PHI |
| Apps' own logs | Django, Celery and `logger.exception` can write an error's text to an app's own CloudWatch log. This project neither causes nor prevents that | Compliance decision in step 9 |
| Retention | Event period confirmed; cleanup scope tested; audit log 6 years | Compliance sign-off |
| End to end | Fake-PHI errors raised in a sample app, then checked in the catcher output, database, screens, emails and logs | Step 5 run for the database, Redis and container logs; step 9 run for screens and emails |
| Known gap | Patient names in class, function, file or task names can't be caught. See the contract | Compliance acceptance recorded |
| Sign-off | Written checklist reviewed with the compliance owner | Signed checklist kept as documentation |

---

## 7. Deployment (steps 10–11)

### ECS services (per environment)

| Service | Notes |
|---|---|
| Receiver | At least 2 tasks, its own ALB (internal or public, per the first open decision), scales on load |
| Screens | 2 tasks, reached through an ALB that depends on the IT access decision |
| Celery worker | 1–2 tasks |
| Celery beat | **Exactly 1 task.** Deploys stop the old task before starting the new one, so two schedulers never run. Jobs are safe to run twice in any case |
| Migrations | A one-off task under the migration role, run before each deploy |

### Data services

- **Postgres:** as the hosting decision decides.
- **Redis:** two options, an open decision:
  - ElastiCache, which is a managed cache and not RDS, with encryption and AUTH;
  - a Redis container on ECS.

  **Proposal:** ElastiCache if IT allows it, because Redis here is small and its loss only affects rate limits and job timing.

### Terraform

- **Where.** Terraform lives in cha-platform-infra.
- **Modules (proposal).** One module each for the tracker's services, the data services, the audit export bucket and the alarms, instantiated per environment. How this fits the repo's existing conventions is unknown and needs IT input.

### Environments

| Environment | Purpose |
|---|---|
| Development | Local Docker Compose on WSL (step 5, `e2e/`): sample app and worker, receiver, Postgres at the same major version as production, Redis. The screens join in step 8 |
| Staging | Tests the tracker itself, with fake data only |
| Production | The real tracker |

**Open decision:** does the production tracker receive reports from apps' staging environments as well as their production environments? The contract's `environment` field and per-environment keys suggest yes. **Recommendation:** yes, with alerts for production only.

### Settings from the end-to-end run (for step 10)

- **gunicorn's address.** `tracker/gunicorn.conf.py` sets no `bind`, so in a container gunicorn would listen only on 127.0.0.1. Pass `--bind 0.0.0.0:8000`, as `docker/receiver/Dockerfile` does.
- **gunicorn's admin socket.** gunicorn 27.0.1 opens a control socket by default, which can change the number of workers, reload or shut down. Nothing here uses it, and the receiver's user has no home folder to put it in. Pass `--no-control-socket`, as the Dockerfile does. If the task definition replaces the image's command, it must repeat both options.
- **The receiver's image isn't reproducible yet.** `docker/receiver/Dockerfile` pins its base image by tag, and `tracker/requirements.txt` pins only direct packages. Pin the image by digest, and install from a lock file with hashes.
- **Postgres's own log.** Set both of these, as `e2e/compose.yaml` does:
  - `log_min_error_statement = panic`, because by default Postgres logs the full text of a failed statement, which can include stored values or a key hash;
  - `log_error_verbosity = terse`, because constraint errors add DETAIL lines that quote the row ("Failing row contains …", "Key (…)=(…) already exists").

  They don't cover everything. Type errors, such as "invalid input syntax", quote the value in the main message, which neither setting removes.

### Pilot (step 10, proposal)

- **Apps.** Data Crunch and Smart Route, the suggested pilots.
- **Setup.** Install the catcher from a release tag, give each environment its own key, and remove the pilots' sentry-sdk.
- **Comparison.** Run for 1–2 weeks against CloudWatch Logs.
- **Pass criteria:**
  - every logged traceback has a matching event;
  - no fake PHI is found;
  - no measurable latency change;
  - no unexplained 401s or 400s;
  - `scrubbed_count` is zero or explained;
  - no growth in memory, threads or connections while the receiver is unreachable. The end-to-end run doesn't measure this.

### Rollout (step 11)

- **Apps.** The remaining backends, one at a time, with the same per-app checks.
- **Rollback.** Per app, with `OMNI_ERROR_ENABLED=false`.
- **Removing Sentry.** Remove sentry-sdk from all 12 repos, then do a final sweep for Sentry code and DSNs.
- **Distribution (open).** Tagged git URL, private package index or copied wheel. The step 2 suggestion is a git URL for the pilots, then a private index before rollout.

### JavaScript catcher for the Next.js frontend (step 11)

- **Contract.** It must send v1 reports unchanged: same fields, formats, response handling and scrub rules. Contract changes would need v2 and compliance approval, so this design assumes none.
- **No key in the browser (proposal).** A browser can't keep a secret, and the receiver should never be called from browsers.
  - Browser code posts error details to a same-origin route on the frontend's own Next.js server.
  - That server route builds and scrubs the v1 report, applies a limit per session, and forwards the report with the app key held on the server.
  - Errors on the Next.js server side use the same path directly.
  - The route accepts posts only from signed-in sessions.
- **Routes.** These come from Next.js route definitions, mapped to the contract's `<name>` form (for example, a `[id]` segment becomes `<id>`). They never come from `window.location`. A route that doesn't fit is `null`.
- **Frames.** Minified bundles produce meaningless file names that change every release, which would split issues. **Proposal:** map frames with source maps on the Next.js server before sending, and never ship source maps to the public. If that isn't ready, start with server-side errors only.
- **Never sent.** Error messages, URLs, component props, local storage and session data.
- **Timeline risk.** This step wasn't fully counted in the 10–14 week estimate. Flag extra time.

### Step 12 (end of project, brief)

- Release tags would need a new contract field, so they need v2 and compliance approval.
- Commit linking.
- A Grafana link.
- Other nice-to-haves.

---

## 8. Risks and what's not covered

| Risk | Mitigation |
|---|---|
| Names in code (patient names in class, function, file or task names) aren't caught by scrubbing | Known gap from the contract. Treat the database as sensitive. Compliance accepts it in step 9. Open decision on dropping `error_type` from alerts |
| Self-managed Postgres (options A and C) adds operations work for one developer | Hosting decision; tested restores; keep to core features |
| One developer, 10–14 weeks, and the JS catcher wasn't counted | Keep scope tight; the JS catcher could start with server-side errors only |
| Error storms overload the database or flood the inbox | Rate limit per key, issue-row load test, cooldowns, global email cap |
| A single-AZ database loses reports during an outage (catcher retries for about 5 seconds) | Accepted for a service that isn't patient-facing. RPO and RTO answers may add a standby |
| Event retention unknown | 90 days assumed for planning. Compliance decides |
| How Identity works (protocol, groups) is unknown | Open decision. Sign-in is built last in step 8, behind a small adapter |
| Email deliverability and mail service unknown | Open decision. Test delivery in staging |
| Beat running twice or not at all | Single-task service; jobs safe to run twice; alarm if a job hasn't run on time |
| Audit export fails without anyone noticing | Row-count check and CloudWatch alarm; restore test |

**Not covered:**

- Release tags, commit linking and Grafana until step 12.
- Performance monitoring and tracing.
- Frontend session data and replay.
- Errors the catcher can't see (see catcher/README.md).
- Uptime monitoring of the apps.
- Any reporting outside the v1 contract.

---

## 9. Open decisions

Sorted by the step that needs the answer. Postgres hosting questions are in [postgres-hosting.md section 7](../decisions/postgres-hosting.md); only the headline ones are repeated here.

| Question | Options | Recommendation | Who decides | Needed by |
|---|---|---|---|---|
| Where Postgres lives | A ECS + EBS, C EC2, D Aurora, E shared Omni (B not viable) | Per [postgres-hosting.md](../decisions/postgres-hosting.md): C by default. Answer its section 7 questions first | Team, IT | Step 3 |
| Why RDS was rejected, and does that also exclude Aurora? | Cost, policy, control, past incident | Answer first; it decides between C and D (hosting doc question 1) | Team, IT | Step 3 |
| Which AWS services the BAA covers in our account | EC2, EBS, ECS, Fargate, S3, KMS, ElastiCache, Aurora, mail service | Confirm before step 10 | IT, compliance | Step 3 |
| Database on-call, RPO and RTO | Single-AZ with tested restore, or a standby | Single-AZ plus tested restore unless the targets demand more | Team, IT | Step 3 |
| Client IP in the audit log | Store it, or not | Store it | Compliance | Step 3 |
| Which apps run on Railway and which on AWS, and how apps outside AWS reach the receiver | Public receiver endpoint; allow-listed public endpoint; private link from Railway; move apps to AWS | Public endpoint for the ingest URL only, with keys, rate limits and optionally WAF; screens stay private (see the top of this document) | Team, IT, compliance | Step 4 |
| Receiver placement | Own ECS service, or inside the Omni Sentry App | Own service, same codebase | Team | Step 4 |
| Malformed key definition | Issued-key format only, or the catcher's 1–256 ASCII rule | Issued-key format (section 2) | Team | Step 4 |
| Rate limit per key | 20/s with 200 burst, other; fail open or closed when Redis is down | Proposal; fail open | Team | Step 4 |
| Key cache time (revocation delay) | 0–60 s | 30 s | Team, compliance | Step 4 |
| Error report retention period | 30, 90, 180 days, other | 90 days as the planning assumption | Compliance | Step 6 |
| Spike thresholds | Section 4 proposal (≥ 20 and ≥ 5× 7-day same-hour median), other | Proposal, tuned during the pilot | Team | Step 6 |
| Audit export Object Lock (compliance mode, 6 years) | Approve, governance mode, no lock | Approve compliance mode (hosting doc question 12) | Compliance | Step 6 |
| Retention for hourly counts and `alert_log` | 13 months, other | 13 months | Team, compliance | Step 6 |
| Events partitioning | None, by time | None unless volume heads to the high case | Team | Step 6 |
| Mail service and shared inbox address | Amazon SES, an existing Omni relay, other | Whatever IT already runs under the BAA | IT | Step 7 |
| Drop `error_type` from alerts? | App + error type + link; app + environment + link | Drop it (build plan proposal), given the names-in-code gap | Team, compliance | Step 7 |
| Alert kind in the subject | Allowed, or not | Allowed; it isn't report data | Compliance | Step 7 |
| Cooldowns and global email cap | Section 4 proposal, other | Proposal | Team | Step 7 |
| Screens technology | Plain Django templates, a JS framework | Plain Django templates | Team | Step 8 |
| Identity sign-in protocol | OIDC, SAML | Whichever Identity supports; OIDC if both | IT | Step 8 |
| Roles and where they come from | Identity groups, roles assigned in the tracker | Identity groups if available | Team, IT, compliance | Step 8 |
| Session timeouts | 15-min idle / 8-h maximum, other | Proposal | Compliance | Step 8 |
| Pilot apps | Data Crunch and Smart Route, others | Data Crunch and Smart Route | Team | Step 10 |
| Does production receive apps' staging reports? | Yes, or a separate tracker per environment | Yes; alerts for production only | Team | Step 10 |
| Catcher distribution | Tagged git URL, private index, copied wheel | Git URL for the pilots, private index before rollout | Team, IT | Step 10 |
| Screens network access | Internal network or VPN only, public behind Identity | Internal only if staff have VPN | IT | Step 10 |
| Redis hosting | ElastiCache, container on ECS | ElastiCache | Team, IT | Step 10 |
| Terraform layout in cha-platform-infra | Follow the existing conventions there (unknown) | Ask IT before step 10 | IT | Step 10 |
| JS catcher key handling | Server-side proxy route, public key in the browser | Server-side proxy; never a key in the browser | Team, compliance | Step 11 |
| JS catcher scope and source maps | Server-side errors only first; source-mapped browser errors | Server-side first, browser errors after | Team | Step 11 |
