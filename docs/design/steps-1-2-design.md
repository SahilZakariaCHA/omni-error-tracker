# Omni Error Tracker: as-built design (steps 1–2)

Status: as built, merged and reviewed
Date: 2026-12-21
Scope: step 1 (the v1 report contract) and step 2 (the Python catcher) of the build plan (`docs/build-plan.md`). The rest of the system is in `docs/design/system-design.md`.

This document explains what was built and why. The rules themselves live in the READMEs and aren't repeated here:

- Contract: `contract/README.md`, with the data files in `contract/v1/`.
- Catcher: `catcher/README.md`.
- Commit history and review rounds: `docs/pr/step-1.md` and `docs/pr/step-2.md`.

---

## 1. Purpose

Omni is replacing Sentry because there is no BAA with Sentry. Steps 1 and 2 cover the sending side.

- **Step 1, the contract.** It fixes what an error report may contain and how the receiver answers. Its main aim is that patient data has no field to travel in: there is no field for error messages, local variables, request bodies, headers, cookies, real URLs or user details. The contract is a set of language-neutral files and tests, so the Python catcher, the receiver (step 4) and the JavaScript catcher (step 11) are all tested against the same definition.
- **Step 2, the catcher.** It is a Python package each Django app installs. It catches errors from requests, Celery tasks and logs, builds v1 reports and sends them. It must never slow, crash or block the app, and it must never send anything the contract doesn't allow.

---

## 2. Architecture

```mermaid
flowchart LR
  subgraph APP["Django app or Celery worker process"]
    direction TB
    H1["Django got_request_exception"]
    H2["Celery task_failure"]
    H3["Root log handler<br/>(ERROR + exception)"]
    MW["Route middleware<br/>(route for logged errors)"]
    CAP["Capture, on the app's thread<br/>copy type, files, functions, lines<br/>skip repeats within 60 s"]
    Q[["Queue, 100 reports<br/>drop when full"]]
    subgraph BG["Background thread (one per process)"]
      direction TB
      B["Build report<br/>allowlist → format check →<br/>scrub → truncate to 50 frames"]
      T["Transport<br/>one HTTPS connection, reused<br/>5 s per operation, 10 s per attempt"]
    end
    C[("Contract copies<br/>protocol.json, report.schema.json")]
  end
  R["Receiver (step 4)<br/>POST /api/errors/v1/events<br/>X-Omni-Error-Key"]

  H1 --> CAP
  H2 --> CAP
  H3 --> CAP
  MW -.-> CAP
  CAP --> Q --> B --> T
  C -.-> B
  T -- "v1 JSON over TLS 1.2+" --> R
  R -- "202, 401, 429, 4xx, 5xx" --> T
```

- **The app's thread does very little.** It only copies type names, file paths, function names and line numbers, then queues them. The exception, its frames and the request are never queued. Building the report, scrubbing and sending all happen on the background thread.
- **The contract ships inside the package.** Its two data files are read at startup, and a test checks that the copies are byte-for-byte equal to `contract/v1/`. The patterns are never retyped in code.
- **Forked processes start clean.** A gunicorn worker or Celery pool process gets its own queue, thread and connection. Reports queued in the parent stay with the parent.

---

## 3. Key decisions

### Contract (step 1)

| Decision | Reason |
|---|---|
| A closed schema: unknown fields are rejected at every level, and each field has a strict format | A leak becomes a 400, not a stored event. A field such as `message` can't be added quietly |
| Version in the URL (`/api/errors/v1/events`), and any added, removed or tightened field means v2 | Old catchers keep working while a new version rolls out, and every change to what may be sent gets a compliance check |
| `route` is the resolver's pattern, never the real URL. Segments without letters are rejected | A real path can hold IDs, SSNs and dates. The cost: a genuine route such as `/edi/837/` is sent as `null` |
| `file` is a relative module path. If no known root matches, it becomes `<redacted>` | Absolute paths contain usernames and machine layout. `<redacted>` is never the original path |
| Only the final exception of a chain is reported | Causes often carry the data that caused the failure. Their frames add little to grouping |
| Optional `event_id`, a random UUID reused on every retry. Duplicates are unique on (app, environment, event_id) | A retry after a lost answer must not store the report twice. The plan first used (app, event_id). Adding environment in `5663e9c` means a staging report can never block a production one |
| Optional `task`, the registered Celery task name only | Celery errors need some context, but task arguments and IDs can hold patient data |
| Scrub and accept: a scrubbed report still gets 202, and the receiver flags it and counts it per app | Rejecting would lose the error. The flag and the counter, which cleanup never lowers, show that a catcher is leaking or out of date |
| Fingerprint: error type plus the first 3 distinct in-app (file, function) pairs, without line numbers, computed after scrubbing | 3 separates different callers of a shared helper without splitting an issue every time outer code changes. Line numbers would open a "new" issue after any edit higher in the file |
| 32,768-byte limit, 50 frames, with truncation that keeps the fingerprint's frames | The largest valid report is 20,139 bytes, so a correct catcher never gets a 413. Truncating never changes the grouping |
| 503 when the database is down, never 401 | A 401 makes the catcher pause for 5 minutes, which would turn a short outage into a long one |
| Responses never echo a submitted value, field name or validator message | An unknown field's name could be a patient's name, and validator messages quote the rejected value |
| Fixtures are committed and rebuilt by scripts. Fingerprint vectors are hashed with a separate tool (`openssl`) | The files are the source of truth for both sides. A separate tool can't confirm a mistake made by our own code |

### Catcher (step 2)

| Decision | Reason |
|---|---|
| Standard library only, with no runtime dependencies. Django isn't declared either | Installing the catcher can't change an app's library versions, and there is less to review and patch |
| Three hooks: Django's request signal, Celery's failure signal and a root log handler. The loggers that would repeat a signalled error are skipped | Together they cover unhandled requests, failed tasks and logged exceptions, without reporting one failure twice |
| For Celery, prefer the live exception over the one in the signal. With no exception, report nothing | Celery passes a stand-in class for exceptions it can't pickle, which would give the wrong error type |
| A per-process table of recent exceptions (60 s, last 8) instead of a marker on the exception | Code often logs an error and then re-raises it. Writing to the app's exceptions changed them, as the first review found |
| A queue of 100 that drops when full, and one daemon thread with one persistent connection | The app never waits on the network. Reusing the connection matters most: a new connection per report was 2.7x slower and used 3.2x the bytes (`docs/decisions/protocol-benchmark/`) |
| Answers handled exactly as the contract says, with at most 3 attempts | Retries reuse the `event_id`, so the receiver can drop duplicates |
| Time limits: 5 s per network operation, 10 s per attempt in total | A receiver that answers very slowly can't hold the thread for long |
| Starting never fails Django. A missing or bad setting leaves the catcher off, with one warning that names the variable, not its value | Error tracking must never take an app down, and setting values (the key) must never reach logs |
| The thread starts with the catcher and again after a fork | The app's own threads never start it, which avoids a possible deadlock, and `atexit` can always flush |
| Folders that hold home folders are refused as project root, ignoring case | Stripping `/home` would leave `jane/app/x.py`, with the username first. A single user's folder is allowed, because all of it is stripped |
| Plain HTTP only in development, and only to loopback or private addresses, checked after DNS | Local Docker Compose (step 5) needs plain HTTP. A typo or bad DNS answer must never send reports unencrypted to the internet |
| Up to 2 seconds of flushing at shutdown, through `atexit` and Celery's shutdown signals. The flush is final | Errors just before shutdown are often the important ones. Exit must still stay quick |

---

## 4. Trade-offs and known limits

The details are under "What scrubbing can't catch" in `contract/README.md` and "Known limits" in `catcher/README.md`.

### What the contract can't catch

| Limit | Effect | Status |
|---|---|---|
| Patient names in class, function, file or task names | Look like ordinary code, so they pass | Known gap. Fixtures are marked `known_gap`. Recorded for the step 9 compliance review. One reason for the proposal to drop `error_type` from alerts |
| Usernames used as folder names inside a project, such as `src/jane/` | Pass the home-folder rule | Known gap |
| 7–8 digit runs in `file`, short or unusual numbers | Allowed, so dated migration names survive | Known gap |
| A Django app named `home` with an uncommon subfolder | Redacted and counted as scrubbed | Add the folder to the rule's list if it happens |
| Two raises of the same type in one function | Group together, because lines are ignored | Lines stay on each event |

### What the catcher can't do

- **Not caught.** Errors while a response is streaming, processes killed outright (SIGKILL, Celery's hard time limit), management commands and scripts. For an `ExceptionGroup`, only the group itself is reported.
- **A down receiver loses reports.** Retries cover about 5 seconds. After that, reports are dropped, with a 100-report queue per process. This is accepted because error tracking isn't patient-facing.
- **Untested workers.** gevent and eventlet are untested, and so is uWSGI.
- **A 429 on the last attempt still waits.** The report is dropped, but the `Retry-After` wait (up to 60 s) still applies before the next report. Only the background thread waits.
- **Address lookup isn't time-limited.** A slow DNS server can delay sending, but never the app.
- **Memory.** Up to 8 recently reported built-in exceptions stay in memory, with their frames, until newer errors replace them.
- **Repeats.** Only the last 8 reports are remembered, so a late repeat of an older error can be sent again.
- **A project root containing a line break isn't fully checked.** That isn't a realistic setting.

---

## 5. How it's tested

All tests use fake data only: SSNs starting `000`, phone numbers 555-01xx and `example.com` addresses. The full suite (`contract/tests` and `catcher/tests`) has 905 tests, and passed three times in a row before step 2 was merged.

### Contract: 495 tests

- **The schema** is valid draft 2020-12 and closed at every level. Its field names exactly equal the allowlist.
- **Every payload** in `manifest.json` gives its expected status, error code and schema result. No fixture file is unlisted or missing.
- **HTTP cases** cover every status and error code, check order (for example, a bad key with an oversized body gets 401), and duplicate sequences with their expected stored counts.
- **Fingerprint and truncation vectors** match hashes made by a separate tool. All "must match" and "must differ" pairs hold.
- **Fake-PHI payloads** each name what should catch them: the schema, the scrubber, or nothing (`known_gap`).
- **The generator scripts** rebuild the committed fixtures exactly.

### Catcher: 410 tests

- **Unit tests.** Settings, paths, routes, report building, scrubbing and truncation, checked against the contract's own fixtures and vectors.
- **Sending.** An HTTPS mock receiver replays each distinct answer in `http_cases.json` and checks attempts, the 401 pause, 429 waits, a full queue, timeouts, stale and closed connections, slow answers, untrusted certificates, forks and the shutdown flush.
- **Hooks.** Django requests (sync and async), logged errors and Celery failures, including unpicklable exceptions, retries, `raise X from Y` and a log followed by a re-raise.
- **Fake PHI.** Errors from `catcher_inputs.json` are raised through the real hooks. None of the strings that must never appear reach the receiver or the catcher's own logs.
- **Real servers.** gunicorn with and without `--preload`, and Celery's prefork pool. Every error is reported exactly once, and queued reports are sent at shutdown.
- **Speed and failure.** With the receiver down, silent, slow or sending its answer slowly, requests aren't measurably slower and the app keeps answering.
- **Mutation checks.** Each bug fixed in review was put back by hand to confirm that its new test fails.

### Coverage and review

- **Versions.** Checked on Python 3.10, 3.12 and 3.14, with Django 4.2 to 6.1 and Celery 5.3 to 5.7. Coverage was 95%. The 3.10 and 3.14 runs predate the review fixes.
- **Reviews.** Four review rounds (security and code). All medium and higher findings were fixed. Low findings are recorded as known limits. Details are in `docs/pr/step-2.md`.

### Not tested until later steps

- **Step 4:** the real receiver's answers, duplicate handling in the database, and the receiver's second scrub and its count.
- **Step 5:** an end-to-end run with the real receiver.
- **Step 10:** real network conditions, during the pilot.
