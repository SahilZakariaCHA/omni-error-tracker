# Step 4: the receiver

Branch `step-4-receiver`, from `main` at `d097d64` (step 3 merged). I'll check HEAD before each commit. Tests come first in every phase (RED, then GREEN), with one commit per phase. Nothing is pushed. Once approved, this plan is saved as `docs/plans/step-4.md` and committed first.

I planned this myself, without subagents. I checked it against `CLAUDE.md`, `docs/design/system-design.md` (section 3 and the open decisions), `docs/plans/step-3.md` (section 6, the step 4 outline), `tracker/README.md` ("For step 4": S7, S8 and the raw-SQL rule) and `contract/README.md`.

## 1. Context

Step 3 built the schema, the role grants and the key format. Nothing accepts reports yet. Step 4 adds `POST /api/errors/v1/events`. It:

- runs the contract's checks in the contract's order;
- scrubs and fingerprints each report;
- stores each report in one transaction, as the `tracker_receiver` role;
- answers 503 whenever the database can't be reached, and never 401 for a key it couldn't look up;
- rate-limits each key;
- logs no submitted values.

Two choices are still open with the team: where the receiver runs (its own service, or inside the Omni Sentry App) and whether its endpoint is public or internal. The code must work either way.

When this step is done:

- every manifest payload, every `http_cases.json` case, and every fingerprint and truncation vector passes against the real receiver on local Postgres, with Redis;
- fake PHI appears in no table and no log;
- concurrent duplicates store exactly once;
- coverage stays at 80% or more.

## 2. Decisions I need from you

These are separate from the open team questions in section 3. Approving this plan accepts the recommendations.

| # | Decision | Recommendation |
|---|---|---|
| D1 | **Code layout** | A new Django app, `tracker/receiver/`, with no models. It has five modules. `contract.py` is pure: it parses, validates, scrubs and fingerprints. `keys_lookup.py` holds the key cache and the lookup. `ratelimit.py` is the Redis bucket. `store.py` holds every SQL statement the receiver runs; it is the only module that touches the database. `views.py` is a thin view that runs the checks in order. A separate entry point serves the receiver on its own: `config/settings/receiver.py`, `config/urls_receiver.py` and `config/wsgi_receiver.py`. To embed the receiver in another Django project, include `receiver.urls` there. |
| D2 | **New runtime pins** | Move `jsonschema==4.26.0` from the dev requirements into `tracker/requirements.txt`. Add `redis` (redis-py), with its exact version checked when I install it. Add `gunicorn==27.0.1`, the same pin the catcher tests use, for the live tests. Compose gets a Redis service pinned by tag and bound to 127.0.0.1. The tracker test run stops, rather than skipping, if Redis isn't reachable, just as it does for Postgres. |
| D3 | **Proving the grants** | The in-process tests run every receiver request after `SET ROLE tracker_receiver`, which the local owner may do. The live tests (phase 5) start gunicorn **logged in as `tracker_receiver`** against the test database. That covers real chunked and missing `Content-Length` requests, real database-down cases and concurrency. The production setup stays the same: `TRACKER_DB_USER` is set per service. |
| D4 | **Unexpected errors** | Any database error, or any other unexpected exception, gets 503 `unavailable`. The log line holds fixed text with the exception class, plus the SQLSTATE and constraint name for a database error (S8). The contract has no 500 code, and a retry is harmless. Django's own error page and emails never run. |
| D5 | **Inactive app** | A key whose app has `active = false` gets 401, the same as a revoked key. |
| D6 | **Request ID** | The receiver generates a UUID4 for each request, logs it and returns it in `X-Request-ID`. It never reads or logs an incoming request-ID or trace header, because header values are never logged. |
| D7 | **Counters on 400** | `invalid_report` adds 1 to `invalid_report_count`, and `app_mismatch` adds 1 to `app_mismatch_count`. The counter belongs to the **key's** app, never to the app named in the report. Each update is one short statement. If it fails, the failure is logged and the answer is still 400. Other 400s are not counted. |
| D8 | **Times on issues** | `first_seen` and `last_seen` come from the database's `now()`, not from the sender's `timestamp`. The contract says the sender's clock isn't trusted for retention. The report's `timestamp` is stored on the event as sent. |
| D9 | **Key cache and an outage** | Each process caches successful lookups only, keyed by the HMAC and never by the key. The cache holds the key id, app id, app name and environment, for up to `RECEIVER_KEY_CACHE_SECONDS`. If a key is cached when the database goes down, an invalid report still gets 400, and the failed counter update is logged, as system design section 3 says. A key that isn't cached gets 503, as the HTTP cases expect. The case replay starts every case with an empty cache. This plan records the difference. |
| D10 | **Strict headers** | `Content-Length` must be digits only (up to 32,768 gets past check 4). A `Transfer-Encoding` header, or a body shorter than `Content-Length`, gets 400 `bad_request`. Any `Content-Encoding` header gets 400. `Content-Type` must be `application/json`, optionally followed by `; charset=utf-8`; both parts are case-insensitive. A method other than POST gets 405 with the standard error body. Slashes are never added to paths. |
| D11 | **Load test** | Run locally on WSL as a measurement, not a gate. Results go in `docs/decisions/receiver-load-test.md`. The real numbers come from the pilot (step 10). |

## 3. Open team questions, and how the code stays neutral

None of these block step 4.

| Team question | How step 4 handles it |
|---|---|
| Where it runs: its own ECS service, or inside the Omni Sentry App | A self-contained Django app plus its own entry point (D1). Only `store.py` and the settings depend on the host, and nothing else imports Django's database layer. |
| Public or internal endpoint; allow-listed IPs; WAF | The code doesn't change. It never reads the client IP or proxy headers, and it never rate-limits by IP. Host names aren't checked (nothing reads them; see section 9). The network side belongs in step 10. |
| What counts as a malformed key | One function decides: `errors.keys.is_well_formed`, the issued-key format. |
| Rate per key, burst, failing open or closed | Settings `RECEIVER_RATE_PER_SECOND` (20), `RECEIVER_RATE_BURST` (200) and `RECEIVER_RATE_LIMIT_FAIL_OPEN` (true). Tests cover both open and closed. |
| Key cache time (how long a revoked key keeps working) | `RECEIVER_KEY_CACHE_SECONDS`, default 30. Settings checks refuse values outside 0 to 60. |
| Statement timeout | `RECEIVER_STATEMENT_TIMEOUT_MS`, default 3000, set with `SET LOCAL` inside each receiver transaction, so it doesn't depend on the host's connection options. |
| Redis hosting | `RECEIVER_REDIS_URL` accepts both `redis://` and `rediss://`. |
| Load balancer idle timeout over 30 s | Infrastructure only (step 10). |
| Production receiving apps' staging reports | No code impact. The environment comes from the key. |

## 4. Design

**Checks, in `protocol.json`'s `check_order`.** The first failure decides the answer.

1. **Key format.** The key is missing or fails `is_well_formed`: 401, without touching the database.
2. **Key lookup.** The key is hashed with `hash_key` and looked up by one SQL equality: `app_keys JOIN apps WHERE key_hash = %s AND revoked_at IS NULL`. An unknown key, a revoked key or an inactive app gets 401. A database error gets 503. Every 401 has the same body and the same headers.
3. **Rate limit.** A token bucket per key id, run as one Lua script in Redis. Over the limit gets 429, with `Retry-After` set to `ceil(wait)` and kept between 1 and 60. Redis has a socket timeout of about 100 ms. If Redis fails and the limit fails open, the report passes, with at most one warning a minute per process.
4. **Content-Length** missing, invalid or chunked: 400. Over `max_body_bytes`: 413. **The body is not read until this check passes.** Nothing in the middleware or the view touches `request.body` or `request.POST` before it.
5. **Content type and encoding** (D10): 400 `bad_request`.
6. **Strict JSON.** Decode as UTF-8 first, and reject a byte order mark. Reject duplicate keys, `NaN` and `Infinity`, and any number with a decimal point or exponent. Nesting may be at most `max_json_depth` levels, measured iteratively. Any error from the parser, including `RecursionError`, gets `invalid_json`.
7. **Schema** (`Draft202012Validator`, loaded once from `contract/v1`) **and a real date.** Failure gets `invalid_report`. The validator's message is never read.
8. **App and environment** must match the key's, or the answer is `app_mismatch`.
9. **Scrub and fingerprint.** `scrub` returns a new report and a `scrubbed` flag. The flag is true only if a value changed and the original wasn't already the placeholder. The fingerprint follows the contract's five steps, on the scrubbed report.
10. **One transaction** (`store.write`).

Limits, patterns, codes and placeholders all come from `protocol.json` and the schema, and none are retyped in code.

**The transaction.** Locks are always taken in the same order: the issue, then the app.

1. `SET LOCAL statement_timeout`.
2. `INSERT INTO issues ... ON CONFLICT (app_id, environment, fingerprint) DO NOTHING`, then `SELECT id, status ... FOR UPDATE`.
3. `INSERT INTO events ... ON CONFLICT (app_id, environment, event_id) WHERE event_id IS NOT NULL DO NOTHING RETURNING id`. If no row comes back, the report is a duplicate. **The whole transaction rolls back**, including an issue created in step 2, and the answer is 202.
4. `UPDATE issues SET event_count = event_count + 1, last_seen = now()`. A resolved issue also gets `status = 'unresolved'`, `regressed_at = now()`, and `resolved_at` and `resolved_by` set to NULL. An ignored issue stays ignored.
5. If the report was scrubbed: `UPDATE apps SET scrubbed_count = scrubbed_count + 1`.
6. Commit, then answer 202.

All of this is parameterised raw SQL through `connection.cursor()`, never the ORM's `create` or `save` (the README pins this rule). Postgres's own errors never reach a log or a response.

**Responses.** Every response body is `{"success": bool, "data": null, "error": code|null}`, built from the codes in `protocol.json`.

**Logging.** There is one line per request, with fixed keys: `status`, `code`, `key_id`, `app` (taken from the key), `latency_ms` and `request_id`. In the receiver's settings, the `django.request`, `django.security` and `django.server` loggers are routed to a handler that drops them, because they would log paths and `Host` values. An unexpected exception is logged as its class name only.

**Settings checks.** `config/checks.py` gets checks for the new `RECEIVER_*` settings. As with the existing checks, an error names the variable but never shows its value.

## 5. Phases

In each phase: write the tests and watch them fail; implement; run `cd tracker && ../.venv/bin/pytest` (coverage of at least 80%), the root `.venv/bin/pytest` and `ruff`; then commit.

**Phase 0: the plan.** Save this plan as `docs/plans/step-4.md`. Commit: `docs: add step 4 plan`.

**Phase 1: contract module** (`receiver/contract.py`, with no database)

- Tests:
  - every manifest payload's parse and schema outcome, and the date check, match `status` and `code` for every `caught_by` except the key check and the size limit, which are covered in phases 3 and 5;
  - every payload expected to give 202 matches `after_scrub` and `scrubbed`; `known_gap` payloads pass through unchanged and are labelled as gaps in the test names;
  - every fingerprint vector and pair;
  - for every truncation vector, the fingerprint of `expected` equals the fingerprint of `input`;
  - the parser's edge cases: a byte order mark, UTF-16, deep nesting without a `RecursionError` escaping, and nesting at the limit and one over it;
  - scrubbing doesn't change the report it is given;
  - the limits come from `protocol.json` (a test changes the loaded values and sees the behaviour change).
- Commit: `feat: add receiver contract checks, scrubbing and fingerprint`.

**Phase 2: rate limit and Redis** (`receiver/ratelimit.py`; Redis added to compose; Redis checked at harness start)

- Tests:
  - the burst is allowed and the next request is refused;
  - the bucket refills;
  - `Retry-After` is an integer from 1 to 60 at both extremes of the rate;
  - keys don't share buckets;
  - concurrent takes never exceed the burst;
  - with Redis down, the limit fails open with one warning a minute, or fails closed and answers 429 with `Retry-After` 60 when set to;
  - nothing the limiter logs contains the key or its hash.
- Commit: `feat: add per-key rate limit in Redis`.

**Phase 3: endpoint, key lookup and checks** (settings, URLs, WSGI, `views.py`, `keys_lookup.py`, read paths in `store.py`, counters)

- Tests, through Django's test client as `tracker_receiver`:
  - missing, malformed, unknown and revoked keys, and a key for an inactive app, all give the same 401, byte for byte;
  - a malformed key makes no database query (`django_assert_num_queries(0)`);
  - the cache hits, expires and is never filled by a failed lookup;
  - database down (a failing connection) gives 503 for every key state except missing and malformed;
  - each header check (D10);
  - a 413 never reads the body: the test feeds a stream that fails if read;
  - each code in `check_order`, with a test for each pair of neighbouring checks showing the earlier one wins;
  - `invalid_report_count` and `app_mismatch_count` go up on the key's app, and the answer stays 400 if the update fails;
  - the response body has exactly the contract's envelope.
- Commit: `feat: add receiver endpoint with key, rate limit and report checks`.

**Phase 4: the write transaction** (`store.write`)

- Tests, as `tracker_receiver`:
  - a new issue and its event; a second event joining the existing issue;
  - a duplicate `event_id` rolls back everything, including a new issue, and the answer is 202;
  - the first report wins when a later one differs;
  - the same `event_id` in another environment or app is stored;
  - reports without an `event_id` are always stored;
  - a resolved issue regresses: status, `regressed_at`, cleared resolved fields and the count all change;
  - an ignored issue stays ignored;
  - a scrubbed report counts once however many fields changed; a scrubbed duplicate isn't counted; placeholders already present aren't counted;
  - stored values equal `after_scrub`, and `received_at` is set by the database;
  - a statement timeout (another connection holding the issue lock) gives 503;
  - a row the database refuses gives 503, and the logs hold only its class, SQLSTATE and constraint name, with none of the row's values (S8).
- Commit: `feat: store reports in one transaction with duplicate and regression handling`.

**Phase 5: full replay, privacy and concurrency** (live gunicorn as `tracker_receiver`, on committing tests with `available_apps=COMMITTING_APPS`)

- Tests:
  - every `http_cases.json` case, sent over a real socket, including chunked and missing `Content-Length`, the `over_limit` key (its bucket emptied first), and each `stored` result (events, issues, `scrubbed_count`);
  - real database-down cases: gunicorn pointed at a closed port gives 503 for unknown and valid keys and 401 for missing and malformed ones; then "retry after an outage is stored once";
  - every manifest payload through HTTP with its `key`, or the default key, matching `status` and `code`;
  - privacy: after every fake-PHI payload has been sent, a dump of every table and all captured logs (caplog plus gunicorn's stderr) contains none of these:
    - the original values at the `after_scrub` pointers;
    - the string values and field names of rejected payloads;
    - the `must_not_appear` strings from `catcher_inputs.json`;
    - any key or key hash;
  - known-gap values are checked as stored, and labelled as gaps;
  - concurrency:
    - 50 identical reports without an `event_id` give 1 issue with a count of 50 and 50 events;
    - 50 copies of one `event_id` give 1 event;
    - 50 copies of a scrubbed report with one `event_id` give a `scrubbed_count` of 1;
    - a mix of regressions and new reports on one issue doesn't deadlock.
- Commit: `test: replay every HTTP case live as the receiver role, with privacy and concurrency checks`.

**Phase 6: load test and docs**

- Adapt `docs/decisions/protocol-benchmark/bench.py` to the v1 contract. It sends over HTTPS keep-alive to gunicorn: about 120 writes a second, plus a storm on one issue. Record p50, p95 and p99, lock waits (`pg_stat_activity` and `pg_locks` samples), and the sent count against the stored count.
- Docs:
  - `docs/decisions/receiver-load-test.md`;
  - a receiver section in `tracker/README.md`: running it, settings, logging and the D9 note;
  - a short note in system design section 3 that it is built.
- Commit: `test: add receiver load test and document step 4`.

Review fixes, if any, follow as `fix:` commits, as in step 3.

## 6. Risks

| Risk | Mitigation |
|---|---|
| Django or gunicorn reads the body before check 4 | Minimal middleware, CSRF exempt, and a test with a stream that fails if read |
| A library echoes values: `jsonschema` messages, Postgres "Failing row contains", Django's `DisallowedHost` | Validator text is never read. Database errors are logged as class, SQLSTATE and constraint only. Django's loggers are silenced. Phase 4 and 5 log scans test all of this |
| The tests pass as the owner role but the deployed receiver is refused | Every in-process request runs under `SET ROLE tracker_receiver`, and the live tests log in as it |
| The issue row is a hotspot in a storm | Fixed lock order, the per-key rate limit, a statement timeout giving 503, and lock waits measured in phase 6 |
| A Redis outage stalls requests | A short socket timeout, fail open by default, at most one warning a minute |
| Receiver and catcher scrubbing drift apart | Both are tested against the same committed fixtures and vectors. The receiver never imports catcher or contract test code |
| Real PHI in tests | Only fixture data and fake values: `000` SSNs, 555-01xx phones, `example.com`, `sample-app`. The existing fake-data scan covers the new files |

## 7. Verification

```
docker compose up -d --wait postgres redis
uv pip install --python .venv/bin/python -r requirements-dev.txt
.venv/bin/pytest                               # contract + catcher, unchanged
(cd tracker && ../.venv/bin/pytest)            # includes live gunicorn tests; coverage >= 80%
(cd tracker && ../.venv/bin/ruff check .)
(cd tracker && ../.venv/bin/python manage.py makemigrations --check --dry-run)
```

Manual smoke test: run `gunicorn config.wsgi_receiver` as `tracker_receiver` against the local database. Create a key with `errors.keys.create_key`, then `curl` a good fixture (202), the same one again (202, still 1 event), a bad key (401), and a request after `docker compose stop postgres` (503).

Done when:

- both suites pass three times in a row;
- coverage is at least 80%;
- every manifest payload, HTTP case and vector is exercised;
- phases 0 to 6 are local commits on `step-4-receiver`, with nothing pushed.

## 8. Notes from the build

Where the build differs from this plan or adds to it. Each point has tests.

- **gunicorn and `Content-Length`.** gunicorn answers a non-numeric `Content-Length` (`twelve`, `+2`) with its own HTML 400, before the receiver runs. The HTTP case "invalid Content-Length" therefore gets the right status but not the contract's body. The live test checks the status only for that case, and `tracker/README.md` lists it as a known limit. Chunked and missing `Content-Length` requests do reach the receiver, and get the contract's answer.
- **Keep-alive needs `gthread`.** gunicorn's default `sync` worker closes every connection, so the load test uses `gthread`. Step 10 should too, and count workers × threads in the connection budget.
- **Database errors** are described by the driver's class (`QueryCanceled`, `CheckViolation`) rather than Django's wrapper, plus the SQLSTATE and constraint name.
- **Resolved fields.** The receiver role can't read `resolved_at`, `resolved_by` or `regressed_at`. So a regression is a separate `UPDATE`, chosen by the status read under the issue lock, not a `CASE` over those columns. `last_seen` uses `GREATEST(last_seen, now())`, so a transaction that waited for the lock never moves it back, or before `first_seen`.
- **Off-contract answers.** A method other than POST gets 405, and any other path gets 404. Both carry the error code `bad_request`, because the contract defines no other code that fits.
- **The privacy scan** leaves out `django_migrations`, which holds schema metadata, not report data. It also leaves out timestamp-shaped strings, which the contract checks for format only. A rejected payload's string counts as leaked only if it isn't part of text that may legitimately be stored: a stored value, a contract name or a column name. The original values the scrubber replaced are checked exactly.
- **Known gaps** are each sent in their own test, because they share an `event_id` with `good/request.json`.
- **Load test.** The results are in `docs/decisions/receiver-load-test/`, a folder with `README.md` and `results.json` rather than a single `.md` file. The driver is stdlib-only (`tracker/tests/load_driver.py`), adapted from `bench.py`, which stays as the step 0 record. The test is marked `load` and deselected unless asked for.
- **Pins.** redis-py 8.2.1 and the Redis 8.4.10 image. gunicorn 27.0.1 moves into `tracker/requirements.txt`.

## 9. Review fixes

After the code and security reviews of the first seven commits:

- **Database timeouts.**
  - A new connection gives up after 2 seconds. A live test uses a port that accepts connections and never answers.
  - The final review found that this alone left a kept-alive connection whose path died hanging for minutes, because Django's health check at the start of each request has no timeout.
  - A 5-second TCP user timeout now ends such a connection mid-request, so that request gets 503 after about 7 s.
  - TCP keepalives start after 5 s idle, so Linux drops an idle dead connection about 6 s after its path died. That path is configured but not live-tested.
  - A live test runs the receiver in its own network namespace (`tests/frozen_network.py`) and drops every packet while a connection is open. It hung past 20 s before the fix, and gives 503 in about 7.5 s after it.
  - That test needs unprivileged user namespaces, `ip`, and `tc` with netem, and it checks exactly those first. Without them it fails with the probe's error. It skips, with that reason, only when `TRACKER_REQUIRE_NETNS=0` is set, for a CI job that deliberately can't run it.
- **Role check.** The receiver refuses to work as any role but its own (`WrongRole`, 503), so its column grants always hold. It reads `current_user` in the statement that sets the timeout.
- **Rate limiter breaker.** After a Redis failure, it decides without Redis for 5 seconds.
- **gunicorn.**
  - `tracker/gunicorn.conf.py` sets gthread, request-line and header limits, timeouts and no access log, plus a log filter that keeps only gunicorn's lifecycle lines and withholds the rest.
  - The live tests run under it.
  - A buffering proxy that times out slow clients is recorded for step 10.
- **Host names.** `RECEIVER_ALLOWED_HOSTS` is removed. Nothing reads `Host`, and step 10's load balancer checks it.
- **Writes.**
  - A retry with a stored `event_id` is found before it waits for the issue lock; the unique index still decides races.
  - An issue deleted between its insert and its lock gives 503 (`IssueGone`) rather than a `TypeError`.
- **Services** are built in `ReceiverConfig.ready()`, once per process, before any request.
- **Tests.**
  - The mixed-workload test now proves an issue regressed.
  - The refill test leaves 200 ms per token.
  - The harness refuses a Redis that isn't local database 15, because it flushes it.
- **Recorded, not changed.**
  - Unknown keys cost a lookup each: a per-IP limit or WAF before any public endpoint (team question 1.4).
  - The revoked-key delay and the counted-400 writes are accepted as designed.
- **Final review, low findings, recorded.**
  - gunicorn's log filter keeps only an error's class, with no traceback: a known limit in `tracker/README.md`.
  - The load-test numbers were rerun after the fixes (`docs/decisions/receiver-load-test/`). The code from before the fixes, run the same day, measured the same.
  - The gunicorn config tests now load the file as gunicorn does, so a misspelt setting fails them.
  - The services test checks a fresh process, so it proves Django calls `ready()`.
- **Review of the frozen-network harness.**
  - Fixed:
    - the probe runs the exact commands the test needs, and reports their error;
    - the `TRACKER_REQUIRE_NETNS=0` opt-out;
    - the freeze fails at once if the namespace's shell is gone;
    - stopping waits for the whole process group and escalates to SIGKILL;
    - the forwarders close cleanly and survive a refused connection;
    - the keepalive wording;
    - the load-test ratio;
    - the services test uses the receiver's own settings.
  - Recorded in the tracker README's notes for tests:
    - the frozen-network test's 2-second timing margin;
    - the gunicorn config tests' use of gunicorn internals.
