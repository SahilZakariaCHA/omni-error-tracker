# Step 3: database schema (detailed), with step 4: receiver (outline)

Branch `step-3-schema`, from `main` at `1bfbd85`. Write tests first (RED, then GREEN). One commit per phase. Never push. Once approved, this plan is saved as `docs/plans/step-3.md` and committed first on the branch.

Drafted with the ecc:planner agent, then checked against `docs/design/system-design.md` (sections 2–3), `docs/design/steps-1-2-design.md`, `contract/README.md` and `CLAUDE.md`. Two corrections from that check are marked **(review)**.

## 1. Context

Steps 1 and 2 are merged: the contract and the stdlib catcher, with 905 tests. No server exists yet. Step 3 adds the Django project and the Postgres schema that the receiver (step 4) writes to.

The database must enforce the rules code alone can't:
- duplicates unique on (app, environment, event_id);
- issues unique on (app, environment, fingerprint);
- no event without an issue;
- environment values restricted to the allowed set;
- counters that only go up;
- an audit log that can't be updated or deleted.

Hosting is undecided, so the schema uses only core Postgres: no extensions and no hosting-specific features.

Outcome:
- a migrated schema on local Postgres 18 in Docker on WSL;
- least-privilege database roles;
- tests proving every constraint and privilege;
- migrations that run forward and back;
- the existing 905 tests still passing.

## 2. Decisions I need from you (now)

These are separate from the open team questions in section 3. Approving this plan accepts the recommendations.

| # | Decision | Recommendation |
|---|---|---|
| D1 | **Postgres major version** | **18.** It has been out about 15 months, with several minor releases, and is supported until Nov 2030. 19 is about 3 months old and unlikely to be on Aurora yet. Before phase 1, I'll check whether Aurora supports 18. If it doesn't, the target becomes **17** (supported to Nov 2029), with no schema change. The schema uses nothing newer than Postgres 14. The local image is pinned to `postgres:18.x`, and a test checks that the server's major version matches the setting. |
| D2 | **Project layout** | A new top-level `tracker/` with `manage.py`, `config/` and four Django apps: `errors` (apps, app_keys, issues, events, issue_hourly_counts), `alerts`, `audit` and `access` (grants only). Tests go in `tracker/tests/`. Runtime pins go in `tracker/requirements.txt`, which `requirements-dev.txt` includes. |
| D3 | **One codebase, two entry points** | Yes, as in the system design. Step 3 builds only the shared settings and models. Step 4 adds the receiver's entry point; step 8 adds the screens. |
| D4 | **Contract files** | The tracker reads `contract/v1/` directly through a setting, with no copy. It lives in this repo; Docker builds copy the folder in. |
| D5 | **Scrub and fingerprint code** | Written again in the tracker (step 4). It doesn't import the catcher, and no shared package is created. Both implementations are tested against the same committed fixtures and vectors, which is what the contract was designed for. Tests may use `contract/tests/contract_files.py` helpers as checks. Production code never imports them. |
| D6 | **Key format and hashing** | `oek_` plus 43 URL-safe characters (32 random bytes). The database stores an HMAC-SHA256 of the key, made with a separate server secret `KEY_HASH_SECRET`, as 64 hex characters, plus a short display prefix and a `hash_scheme` column for later rotation. The plain key is never stored. The key pattern is anchored; `is_well_formed` is the check. `KEY_HASH_SECRET` must be at least 32 characters and differ from Django's secret. |
| D7 | **Roles and audit-log protection** | Roles are created outside Django: an init SQL file for local Docker, and ops in production. Some hosting options don't allow creating roles from migrations. Grants are made in migrations, which fail clearly if a role is missing. Six login roles: owner (migrations), receiver, screens, worker, cleanup and readonly, plus a NOLOGIN **audit owner**. The audit log is protected in three layers. No role has UPDATE, DELETE or TRUNCATE on it. Core-Postgres triggers raise an error on any update, delete or truncate, for everyone. And after each migrate an admin runs `manage.py secure_database`, which gives the audit tables and their trigger functions to the audit owner. The migration role then can't drop or disable the triggers. The database itself is owned by the admin, not the migration role. A trigger is used instead of a rule because a rule fails silently. |
| D8 | **Django auth and session tables** | Deferred to step 8. "Who did it" columns store the Identity subject ID as text, with no foreign key. |
| D9 | **Frames column** | `jsonb`, checked to be an array of at most 50 items. |
| D10 | **Test setup** | pytest-django against Docker Postgres, as a **separate pytest run** (`tracker/pytest.ini`). The catcher's tests configure Django at import time, and one process can configure Django only once. The root `pytest.ini` gets `-p no:django`. If Postgres isn't reachable, the run **stops with a clear message** instead of skipping. |
| D11 | **Driver and test packages** | psycopg 3 (`psycopg[binary]`) and pytest-django, each pinned to an exact release, checked when installing. |
| D12 | **Compose now** | A root `compose.yaml` with **Postgres only**: bound to 127.0.0.1, a health check, the roles init file, and fake local credentials in a committed `.env.example`. `.env` is git-ignored. Redis comes in step 4 and the rest in step 5. |
| D13 | **`app_mismatch_count`** (a proposal in the system design) | Included now. It is one more counter that only goes up. |

## 3. Open team questions, and how steps 3–4 stay neutral

None of these block step 3.

| Team question | How steps 3–4 handle it |
|---|---|
| Postgres hosting; RDS and Aurora | Core features only; version in a setting; roles created outside migrations |
| BAA, on-call, RPO and RTO | No schema impact |
| Client IP in the audit log | Nullable column, left empty until compliance decides; it can be dropped by migration |
| Retention periods (events, hourly counts, alert_log) | Settings for step 6, not columns. The schema only has the `received_at` and `last_seen` indexes cleanup needs |
| Partitioning | None. Index on `received_at` |
| Railway apps and a public endpoint; WAF | Infrastructure only |
| Receiver placement | Two entry points from one codebase (D3) |
| What counts as a malformed key | One pattern setting (D6) |
| Rate limit, failing open, key cache time | Step 4 settings with the proposed defaults (20/s, burst 200, fail open, 30 s) |
| Object Lock; dropping `error_type` from alerts | `audit_exports` works either way; issues keep `error_type` for the screens |

## 4. Schema (step 3)

Conventions:
- Primary keys are bigint identity columns.
- Times are `timestamptz` in UTC, and times the server sets use a database default of now().
- Contract formats are checked by the receiver against the schema, not copied into database checks that could drift. The database enforces identity, uniqueness, allowed values and invariants.
- Django's foreign keys are checked at commit, so constraint tests commit or set constraints to immediate.

| Table | Key columns | Constraints and indexes |
|---|---|---|
| **apps** | name, display_name, active, `scrubbed_count`, `invalid_report_count`, `app_mismatch_count`, created_at | Name is unique and matches the contract's app pattern. **(review)** Postgres regular expressions differ from Python's (`$`, lookahead), so the test checks the same accept and reject cases as the schema fixtures, not that the pattern strings are equal. Counters are ≥ 0. A trigger refuses any update that lowers a counter. No role can delete |
| **app_keys** | app, environment, key_hash, key_prefix, hash_scheme, created_at/by, revoked_at/by | key_hash is unique and is 64 hex characters. Environment is in the allowed set. revoked_at and revoked_by are both set or both empty. **A trigger keeps a revoked key revoked.** Index (app, environment). No role can delete |
| **issues** | app, environment, fingerprint, error_type, status, first_seen, last_seen, event_count, resolved_at/by, regressed_at | **Unique (app, environment, fingerprint).** Also unique (id, app, environment), for the composite FK. Fingerprint is `v1:` plus 64 hex. Allowed sets for environment and status. first_seen ≤ last_seen; event_count ≥ 0. Status is resolved exactly when resolved_at is set. **(review)** So in step 4, a regression must clear resolved_at when it reopens an issue. Indexes (app, environment, status, last_seen) and (last_seen) |
| **events** | issue, app, environment, event_id (uuid, nullable), task, route, frames (jsonb), timestamp, received_at, scrubbed | **Partial unique (app, environment, event_id) where event_id is set.** Composite FK (issue, app, environment) → issues, so an event always matches its issue. Deleting an issue that still has events fails. Frames is an array of ≤ 50, **each exactly the contract's four keys with their JSON types**. Indexes (issue, received_at) and (received_at). No column for anything outside the contract |
| **issue_hourly_counts** | issue, hour, count | Unique (issue, hour). Hour falls exactly on the hour. count ≥ 0. **Deleted with their issue (ON DELETE CASCADE).** Index (hour) |
| **alert_rules** | kind, app (empty = all), environment, enabled, spike thresholds, cooldown_hours, updated_at/by | Allowed set for kind. Thresholds > 0. A spike rule has both thresholds |
| **alert_log** | issue (nullable; **emptied by the database when the issue is deleted**, ON DELETE SET NULL), rule, kind, window_start, status, attempts, created_at, sent_at | **Unique (issue, kind, window_start).** Allowed sets for kind and status; attempts ≥ 0. Index (created_at) |
| **audit_log** | occurred_at, actor_subject, actor_name, actor_role, action, object_type, object_id, outcome, request_id, client_ip (nullable) | **No foreign keys.** Outcome is allowed or denied. **The actor and time come from the session** (set per transaction by step 8, from the logged-in Identity session); an insert without them is refused. Indexes (occurred_at), (actor_subject, occurred_at) and (object_type, object_id). Protected as in D7 |
| **audit_exports** | first and last audit ID, s3_object, row_count, checksum, previous_checksum, exported_at | first ID unique; last ≥ first; row_count > 0. Same protection as audit_log |

**Privileges.** Each role gets only the columns it needs; `tracker/README.md` and the test map list them exactly.

| Role | Allowed |
|---|---|
| Receiver | Reads the app, key and issue columns a report needs (including key hashes); raises the apps counters; inserts issues and updates only count, last seen, status, resolved and regressed fields; inserts events' contract fields and reads only their id, app, environment and event_id; nothing on the audit tables |
| Screens | Reads everything except key hashes; adds apps and keys and revokes keys; changes issue status; writes alert rules; adds audit rows without the actor or time columns; reads audit_log |
| Worker | Reads the app, issue and event columns jobs need (not frames, route or task); writes hourly counts and alert send status; adds audit_exports; reads audit_log |
| Cleanup | Reads ids and times and deletes events, issues, hourly counts and alert_log; **nothing at all** on the audit tables, apps or app_keys |
| Readonly | Reads everything except key hashes |
| Audit owner | NOLOGIN; owns the audit tables and their trigger functions |

Only the tracker's roles may connect to the database, and nobody may create temporary tables.

A test checks that every table appears in this map.

**How it maps to Django.** Django constraints cover uniqueness, the partial index and the checks. The composite FK, the cascading FKs, the frame check, the triggers and the grants are raw-SQL migrations, each with a reverse. Reversing any audit trigger refuses to run while the audit tables have rows. `secure_database` (an admin step, not a migration) moves audit ownership and locks database access.

## 5. Phases (step 3)

Each phase: write the tests, see them fail, implement, run the tracker suite and the root suite, then commit.

**Phase 0: the plan.** Commit this plan as `docs/plans/step-3.md`: `docs: add step 3 plan`.

**Phase 1: skeleton, local Postgres and the test harness**
- Tests:
  - settings load;
  - an unreachable database stops the run with a clear message;
  - the server's major version is 18 (the setting);
  - only `plpgsql` is installed;
  - all six roles exist;
  - the contract folder loads, and `protocol.json` is v1;
  - the root suite still collects 905 tests.
- Build: the `tracker/` layout, settings read from the environment, `compose.yaml`, the roles init SQL, `.env.example`, `tracker/pytest.ini` and pins.
- Commit: `chore: add tracker project, local Postgres 18 and test harness`.

**Phase 2: apps and app_keys**
- Tests:
  - duplicate app name;
  - bad app name;
  - bad environment (the allowed set equals the schema's);
  - duplicate key hash;
  - non-hex key hash;
  - revoked_at without revoked_by;
  - each counter can't go down but can go up;
  - a negative counter is refused;
  - 10,000 generated keys all match the pattern and are unique;
  - the HMAC is stable for the same secret and differs for another secret;
  - the plain key appears in no column.
- Commit: `feat: add apps and app keys tables`.

**Phase 3: issues and events, with race constraints**
- Tests:
  - an event with no issue is rejected;
  - an event whose app or environment differs from its issue's is rejected;
  - duplicate fingerprint;
  - the same fingerprint in another app or environment is allowed;
  - duplicate (app, environment, event_id);
  - the same event_id in another environment is allowed;
  - many events with no event_id are allowed;
  - deleting an issue that has events fails;
  - bad fingerprint, bad status, first_seen after last_seen;
  - frames that aren't an array, or have 51 items;
  - received_at is set by the database;
  - an on-conflict insert against the partial index works (step 4 needs it);
  - events have exactly the expected columns;
  - concurrency on real Postgres: 20 connections inserting the same issue give 1 row; 20 inserting the same event_id give 1 event; two transactions locking issue then app don't deadlock.
- Commit: `feat: add issues and events with duplicate and race constraints`.

**Phase 4: hourly counts and alerts**
- Tests:
  - duplicate (issue, hour);
  - an hour that isn't on the hour;
  - a negative count;
  - bad kind;
  - a zero threshold;
  - a spike rule missing a threshold;
  - duplicate alert (issue, kind, window_start);
  - bad status;
  - an alert_log row survives its issue being set to empty.
- Commit: `feat: add hourly counts, alert rules and alert log tables`.

**Phase 5: audit log, exports, roles and grants**
- Tests:
  - each role can do what the map allows;
  - receiver, screens, worker and cleanup get "permission denied" on UPDATE, DELETE and TRUNCATE of both audit tables;
  - cleanup can't even read audit_log;
  - cleanup can delete events and issues;
  - the owner's update, delete and truncate on audit_log are refused by the triggers;
  - no role can delete apps or keys;
  - the receiver can update only the counter columns;
  - every table is in the map;
  - audit_log has no foreign keys;
  - client_ip accepts empty;
  - the reverse migration refuses when audit_log has rows.
- Commit: `feat: add audit log with database-enforced protection and role grants`.

**Phase 6: migrations forward and back, and docs**
- Tests:
  - migrating to zero and back works for every app, twice;
  - `makemigrations --check` shows no changes;
  - fixtures use fake data only;
  - tracker coverage is at least 80%.
- Docs: `tracker/README.md` (running it, roles, settings), and a note in system-design section 2 that the schema is built.
- Commit: `test: verify migrations forward and back, and add tracker README`.

## 6. Step 4 outline (receiver)

**Needs from step 3:**
- the key pattern, generator and HMAC;
- the counters and their trigger;
- the issue unique constraint and the partial event index usable from an on-conflict insert;
- the composite FK;
- the receiver role's grants;
- the test harness.

Phases, tests first in each:
1. **Contract module.** Load `protocol.json` and the schema. Strict JSON parsing: UTF-8 first, no byte order mark, duplicate keys, NaN, floats, depth 32, recursion. The real-date check. Scrubbing with a "changed" flag (placeholders already present don't count). The fingerprint. Tested against every manifest payload (status, code, `after_scrub`), every fingerprint vector and the fake-PHI payloads.
2. **Receiver entry point and key check.** A missing or malformed key (`keys.is_well_formed`) gets 401 without the database. Look the key up by one SQL equality on `key_hash`; use `hmac.compare_digest` for any comparison in Python; add a `hash_scheme` switch before rotating the secret; never log the key or its hash. Otherwise look the key up by its HMAC, compare in constant time, and treat a revoked key as unknown. Every 401 has the same body. A database error gets 503, never 401. A per-process cache of at most 30 s.
3. **Rate limit in Redis** (Redis added to compose). A per-key token bucket. `Retry-After` between 1 and 60 s. If Redis is down, reports are let through, with one warning a minute.
4. **Header and body checks in the contract's order.** Content-Length is checked before any body read: missing, invalid or chunked gets 400, and over 32,768 gets 413. Then content type, JSON, schema and date, and app mismatch. The invalid_report and app_mismatch counters each go up in their own statement; if that fails, the answer is still 400.
5. **The write transaction.**
   - Insert the issue with on-conflict, then lock it.
   - Insert the event with on-conflict on the partial index. If no row was inserted, it is a duplicate: roll back and answer 202.
   - Update event_count and last_seen. A resolved issue is reopened, which sets regressed_at and **clears resolved_at and resolved_by** **(review)**. An ignored issue stays ignored.
   - Lock the app after the issue. If the report was scrubbed, add 1 to scrubbed_count.
   - Commit and answer 202. A statement timeout of about 3 s; a timeout or lost connection gets 503.
6. **Full replay, privacy and concurrency.**
   - Replay every `http_cases.json` case, including stored sequences and every database-down case.
   - The fake-PHI strings appear in no table and no log.
   - Logs hold only status, key ID, app, latency and request ID, as fixed text. A database error is logged as its class, SQLSTATE and constraint name only, never its text, which can hold the refused row's values; a test proves a refused report leaves no row values in the logs.
   - 50 identical reports give 1 issue with a count of 50. 50 copies of one event_id give 1 event. A scrubbed duplicate is counted once.
7. **Load test.** Adapt `docs/decisions/protocol-benchmark/bench.py` to send over HTTPS keep-alive to gunicorn and the receiver: about 120 writes a second, plus a storm on one issue. Record latency, lock waits and that nothing is lost. Results go in `docs/decisions/`.

## 7. Risks

| Risk | Mitigation |
|---|---|
| Aurora doesn't offer 18 yet | Checked before phase 1; fall back to 17 with no schema change |
| A second Django setup breaks the catcher's tests | Separate tracker run; `-p no:django` at the root; a phase 1 test that 905 are still collected |
| Foreign keys are checked at commit, hiding violations | Constraint tests commit or use immediate checks |
| Roles can't be created on some hosting | Roles created outside migrations, grants fail clearly, and an ops runbook in step 10 |
| Someone could remove the audit protection | The migration role can't: the audit tables belong to a NOLOGIN owner and the database to the admin. An admin still could, so the S3 Object Lock export (step 6) is the real 6-year guarantee |
| A deployment talks to Postgres without verified TLS, or with test secrets | Settings refuse both unless the database is on loopback |
| Audit IDs can commit out of order, so the export could skip rows | Noted for step 6: export with a lag or under a lock |
| Receiver and catcher scrubbing drift apart | Both are tested against the same committed fixtures |
| The issue row becomes a hotspot in a storm | Fixed lock order, rate limits, and lock waits measured in the step 4 load test |
| Real PHI in test data | Fake values only: `000` SSNs, 555-01xx phones, `example.com`, `sample-app` |

## 8. Verification

```
docker compose up -d postgres
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest                                   # contract + catcher: 905 pass
(cd tracker && ../.venv/bin/pytest)                # coverage >= 80% enforced
.venv/bin/python tracker/manage.py makemigrations --check --dry-run
```

Done when:
- both suites pass three times in a row;
- tracker coverage is at least 80%;
- migrations go to zero and back cleanly;
- `makemigrations --check` shows no changes;
- the plan and phases 1–6, then the review fixes, are local commits on `step-3-schema`, with nothing pushed.

Check when implementing:
- whether Aurora supports 18;
- the exact `postgres:18.x` tag and its volume path;
- the current psycopg 3 and pytest-django pins (using generic searches only).

Checked: Aurora supports Postgres 18 (since June 2026); the image is `postgres:18.7`, with its data under `/var/lib/postgresql`; the pins are psycopg 3.3.10 and pytest-django 4.14.0.

## 9. Changes after review

The code and security reviews of the first build (findings C1–C8 and S1–S14) led to these changes, all with tests:

- **Cleanup in plain statements.** Deleting an issue cascades to its hourly counts and empties its alert log rows (C1), so cleanup no longer needs to update alert_log.
- **Audit protection the migration role can't undo.** A NOLOGIN audit owner and the admin-run `secure_database` step (S2). Only tracker roles may connect, with no temp tables (S11).
- **Columns, not tables.** Every role is limited to the columns it needs (S1, S10). Audit actors and times come only from the session.
- **More database rules.** A revoked key can never be reactivated (C6). Frames must be exactly the contract's (S9).
- **Settings checks.** TLS to Postgres defaults to `verify-full` (S3). Secrets need 32 characters and must differ (S4). Role names must be plain (S5). The key pattern is anchored (S6).
- **Sharper tests.** Lock-order and deadlock tests (C2). Role switches can't pass as refusals (C3). The real frame-check branch is exercised (C4). Stuck threads fail the run (C5). Coverage of at least 80% is enforced on every tracker run (C7). One test name corrected (C8).
- **A second review pass** (findings 1–8):
  - `secure_database` checks every role and ownership assumption before changing anything.
  - A committed transaction leaves no actor behind.
  - Functions pin their `search_path`.
  - Frames enforce the contract's line range and string lengths.
  - A killed test run cleans up after itself.
  - The ORM caveat for step 4 and the local-only memberships are documented.
- **Recorded, not changed.** S7 and S8 are in the step 4 outline. S12 and the image digest pin are known limits in `tracker/README.md`. `.env.*` files are git-ignored (S13).
