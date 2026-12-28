# Omni Error Tracker: Build Plan

## Context and decisions so far
- Omni is building its own error tracker to replace Sentry. No BAA with Sentry; the existing connection was barely used.
- Option 2: our own error catcher, receiver and database. No Sentry SDK or DSN.
- Stack: Django, Celery + Redis, Postgres, ECS + Terraform. HTMX removed. Postgres not on RDS.
- Protocol: HTTPS (HTTP/1.1, TLS 1.2+) with keep-alive. Chosen after a 100,000-report benchmark per protocol. In the local end-to-end run, the catcher uses HTTP only because the environment is `development` and the address is private. Staging and production refuse anything but HTTPS.
- Alerts: email to one shared dev-team inbox. Content is only app, error type and a link.
- Retention: audit log kept 6 years (HIPAA documentation rule). Error reports kept shorter; period TBD with compliance.
- Release tags, commit linking and other outside connections come last.
- All work stays local on branches. Sahil pushes and opens PRs.

## Step 0. Open decisions (before or alongside step 1)
- Where Postgres lives (not RDS).
- What screens are built with now that HTMX is out (e.g. plain Django templates).
- Receiver inside the Omni Sentry App or its own service.
- Mail service for alerts, and the shared inbox address.
- Error report retention period.
- Two pilot apps. Suggested: Data Crunch and Smart Route (only ones with a live Sentry DSN today).

## Step 1. Report contract (v1)
- Allowed JSON fields: app, environment, error type, route pattern, timestamp, stack frames (file, function, line, in_app). Optional: event_id (random UUIDv4, drops duplicate retries) and task (Celery task name).
- Never allowed: error messages, local variables, request bodies, headers, cookies, real URLs, user details.
- Size limits, app key header name, response codes: 202 accepted, 400 bad report, 401 bad key, 413 too big, 429 slow down, 503 database unavailable.
- Fingerprint (computed by receiver): error type + top 3 in-app frames, without line numbers.
- Full contract: contract/README.md.
- Testing: sample reports (good, bad, oversized, fake PHI) used later by both catcher and receiver tests.

## Step 2. Error catcher module (Python package, installed in each Django app)
- Catches unhandled errors from Django requests, Celery tasks (task_failure) and logged exceptions.
- Builds reports from the allowlist only, using route patterns like /patients/<id>/ from Django's URL resolver.
- Sends from a background thread with a queue; never slows or crashes the app.
- Keeps one HTTPS connection open and reuses it (the benchmark showed this matters most).
- Timeouts, retries with backoff, drops reports when the queue is full, handles 429.
- Configured by env vars: receiver URL, app key, on/off switch, app name, environment.
- Testing: unit tests for report building; fake-PHI tests (fake SSNs, names, dates in messages and variables never appear in the report); mock receiver; receiver-down test (app keeps working); request times unchanged with catcher on.

## Step 3. Database schema
- Tables: apps, issues, events, issue_hourly_counts, alert_rules, alert_log, audit_log.
- From the contract: unique (app, environment, event_id) on events, a scrubbed flag on events, and a scrubbed_count per app that cleanup never reduces.
- Testing: migrations run forward and back; constraints block bad data (e.g. an event with no issue is rejected).

## Step 4. Receiver
- POST /api/errors/v1/events.
- Checks app key (stored hashed), validates against the contract, scrubs a second time, computes fingerprint.
- One transaction: find or create issue, save event, increment count.
- Returns contract response codes; enforces size and rate limits.
- Count invalid_report (400) responses per app, so a catcher sending blocked fields is visible.
- Testing: step 1 sample reports; auth tests (missing, wrong, revoked keys); concurrency test (many identical reports create exactly one issue); load test reusing the benchmark script.

## Step 5. Local end-to-end
- Sample Django app with the catcher, plus receiver, Postgres and Redis, all in Docker Compose on WSL.
- Testing: trigger real errors; confirm correct grouping and that a scan finds none of the fixtures' fake PHI (known gaps left out) in the database, Redis or container logs.
- How to run it, what it tests and what it doesn't: e2e/README.md.

## Step 6. Background jobs (Celery)
- Hourly counts, retention cleanup, spike detection, alert rule checks.
- Audit log excluded from cleanup (6 years).
- Testing: time-controlled tests for cleanup scope, spike detection, audit log surviving cleanup.

## Step 7. Email alerts
- New issue, regression and spike alerts to the shared inbox.
- Content: app, error type, link only. Proposal pending team approval: app, environment and link only (no error_type), since class names can contain PHI.
- Cooldown so one issue can't flood the inbox.
- Testing: Django test email backend; assert no details in content and cooldown works.

## Step 8. Screens
- Issue list with filters (app, status, time), issue detail, resolve and ignore, per-app view.
- Sign-in through Identity, role-based access.
- Every view and change written to the audit log.
- Testing: permission tests (no access is blocked); audit tests (every view and change logged).

## Step 9. Security and HIPAA review
- TLS everywhere, network access limited to apps and receiver, encryption at rest, backups, retention confirmed.
- Review with compliance owner.
- Decide what to do about the apps' own CloudWatch logs, which can hold error text. This project doesn't cover them.
- Testing: full fake-PHI test end to end (catcher, database, screens, emails) plus a written checklist kept as documentation.

## Step 10. Staging and pilot
- Deploy to AWS (ECS, Terraform in cha-platform-infra).
- Apply the settings step 5 found: docs/design/system-design.md, section 7.
- Install catcher in the two pilot apps; remove their Sentry SDK.
- Testing: trigger errors in staging; 1 to 2 week trial compared against CloudWatch.

## Step 11. Rollout
- Install catcher in remaining backends; remove sentry-sdk from all 12 repos.
- Build a JavaScript catcher for Omni-Healthcare-Frontend (Next.js, uses @sentry/nextjs today).
- Testing: same checks per app; final sweep for leftover Sentry code or DSNs.

## Step 12. End-of-project items
- Release tags, commit linking, Grafana link, other nice-to-haves.

## Timeline note
- Original estimate: 10 to 14 weeks for one developer. The JavaScript catcher (step 11) wasn't fully counted, so flag possible extra time.
