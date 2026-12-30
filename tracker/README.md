# Tracker (server side)

The Django project for the error tracker. Step 3 built the database schema and step 4 the receiver. The end-to-end run with the catcher is in `e2e/` ([README](../e2e/README.md)). Jobs come in step 6, alerts in step 7 and screens in step 8. Plans and decisions: `docs/plans/step-3.md` and `docs/plans/step-4.md`. Design: `docs/design/system-design.md`, sections 2 and 3.

It targets **Postgres 18** and uses core Postgres only: no extensions, nothing tied to a host. A test checks the server's major version against `EXPECTED_PG_MAJOR`.

## Running it locally

```
cp .env.example .env                       # fake local values; .env is git-ignored
docker compose up -d --wait postgres redis # Postgres 18.7 on 127.0.0.1:55432, Redis 8.4.10 on 56379
uv pip install --python .venv/bin/python -r requirements-dev.txt
cd tracker && ../.venv/bin/pytest          # tracker tests (needs Postgres and Redis), coverage >= 80%
cd .. && .venv/bin/pytest                  # contract and catcher tests (no database)
```

- **Separate runs.** The tracker tests run separately from the root suite. The catcher's tests configure Django their own way, and one process can configure Django only once. The root `pytest.ini` turns the Django plugin off.
- **No silent skips.** If Postgres or Redis isn't reachable, the tracker run stops at once and says how to start it. It never skips, so a pass always means both were tested.
- **The load test** is deselected unless asked for: `../.venv/bin/pytest -m load --no-cov -s` (see `docs/decisions/receiver-load-test/`).
- **Coverage.** Every tracker run measures coverage and fails below 80% (`tracker/pytest.ini`). Add `--no-cov` when running a single file.
- **Local roles.** The first start runs `docker/postgres/init/01-roles.sql`. It creates the roles and a `tracker` database owned by the admin, as production will be. It runs only on an empty volume. After changing it, run `docker compose down -v` (this deletes local data) and start again.
- **After every migrate, as the admin:**

  ```
  cd tracker && TRACKER_ADMIN_USER=postgres TRACKER_ADMIN_PASSWORD=<admin password> ../.venv/bin/python manage.py secure_database
  ```

  The test run does this itself for the test database. A superuser works as the admin; a non-superuser admin also needs membership in the migration role and the audit owner (step 10 runbook). The command first checks every assumption the protection rests on and refuses, listing each problem:
  - the database or schema `public` is owned by the migration role;
  - the audit owner can log in, is missing, or is the migration role or an app role;
  - the migration role is a superuser or can create roles;
  - any tracker role is a member of the audit owner.
- **A database migrated before commit `ee4c8b2`** can't take the later migrations, because the grants migration was rewritten in place before merge. Recreate it: `docker compose down -v`, then start again.
- **A killed test run** can leave the test database owned by the admin. The next run hands it back automatically before starting.

## Settings

Read from the environment by `config/settings/base.py`. A missing or unsafe value stops start-up with the variable's name, never its value (`config/checks.py`). `config/settings/test.py` fills in fake local values.

| Variable | Meaning |
|---|---|
| `DJANGO_SECRET_KEY` | Django's secret. At least 32 characters |
| `TRACKER_DB_NAME`, `_USER`, `_PASSWORD`, `_HOST`, `_PORT` | Connection (defaults: `tracker`, host `127.0.0.1`, port `5432`). `_USER` is the migration role locally; each service gets its own role in step 10 |
| `TRACKER_DB_SSLMODE` | TLS to Postgres. Default `verify-full`; `verify-ca` is also allowed. Weaker modes are allowed only when the host is loopback |
| `TRACKER_ROLE_<ROLE>` | Name of each database role, if not `tracker_<role>`. Must be a plain lowercase name |
| `TRACKER_ROLE_AUDIT_OWNER` | The NOLOGIN owner of the audit tables (default `tracker_audit_owner`) |
| `TRACKER_ADMIN_USER`, `TRACKER_ADMIN_PASSWORD` | Read only by `secure_database` and the test harness, never by the running app |
| `EXPECTED_PG_MAJOR` | Postgres major version every environment must run (default 18) |
| `CONTRACT_V1_DIR` | The contract files, read in place (default `contract/v1`) |

The receiver's entry point (`config/settings/receiver.py`) adds these:

| Variable | Meaning |
|---|---|
| `KEY_HASH_SECRET` | Secret for the HMAC that stores app keys. At least 32 characters, and different from `DJANGO_SECRET_KEY`. Whatever makes a key (`errors.keys.create_key`) runs on these settings too. No other service gets it |
| `RECEIVER_REDIS_URL` | The rate-limit store. Required. `rediss://` unless Redis is on loopback, and then `ssl_ca_certs` (the CA file) is the only TLS option it may set |
| `RECEIVER_RATE_PER_SECOND`, `RECEIVER_RATE_BURST` | Per-key token bucket (proposal: 20 and 200) |
| `RECEIVER_RATE_LIMIT_FAIL_OPEN` | `true` lets reports through while Redis is down; `false` answers 429 (proposal: true) |
| `RECEIVER_KEY_CACHE_SECONDS` | How long a found key is cached per process, 0 to 60, and so how long a revoked key may keep working (proposal: 30) |
| `RECEIVER_STATEMENT_TIMEOUT_MS` | Per receiver transaction, 100 to 9,000 (proposal: 3,000) |

The background jobs' two workers (`config/settings/jobs.py`) don't use the receiver's settings. They add these:

| Variable | Meaning |
|---|---|
| `JOBS_BROKER_URL` | Celery's Redis. Required. `rediss://` unless Redis is on loopback. The certificate and host name are always checked with `rediss://`; `?ssl_ca_certs=<file>` names the CA and is the only option allowed |
| `EVENT_RETENTION_DAYS` | How long events are kept, 30 to 730 (proposal: 90) |
| `HOURLY_COUNT_RETENTION_DAYS`, `ALERT_LOG_RETENTION_DAYS` | How long hourly counts and the alert log are kept, 30 to 3,650 (proposal: 395, or 13 months) |
| `AUDIT_EXPORT_LOCK_MODE` | S3 Object Lock for audit exports: `COMPLIANCE` or `GOVERNANCE`. Unset, files aren't locked |

Secrets starting `test-only` or `local-only` are refused unless the database is on loopback, so the fake values can't reach a deployment.

## Tables

| App | Tables |
|---|---|
| `errors` | `apps`, `app_keys`, `issues`, `events`, `issue_hourly_counts` |
| `alerts` | `alert_rules`, `alert_log` |
| `audit` | `audit_log`, `audit_exports` |
| `access` | no tables: the grants below, and the `secure_database` command |

What the database itself enforces:

- **One issue per (app, environment, fingerprint)**, and one event per (app, environment, event_id) when there is an event_id. The receiver relies on both through `ON CONFLICT`.
- **An event always matches its issue.** It references (issue, app, environment) together, checked at once, and an issue that still has events can't be deleted.
- **Deleting an issue tidies up after itself.** Its hourly counts go with it (`ON DELETE CASCADE`), and its alert log rows stay with the issue emptied (`ON DELETE SET NULL`). So cleanup deletes expired events, then empty expired issues, in plain statements. A count therefore lives as long as its issue, at most 13 months.
- **Allowed values.** Environments come from the contract, and statuses and kinds from fixed lists. App names follow the contract's pattern, fingerprints are `v1:` plus 64 hex characters, and key hashes are 64 hex characters.
- **Frames are exactly the contract's.** They are a JSON array of at most 50. Each frame has exactly `file` (a string of at most 200 characters), `function` (at most 128), `line` (null, or a whole number from 1 to 9,999,999) and `in_app` (true or false). Nothing else, such as locals or messages, can be stored.
- **An issue is resolved exactly when `resolved_at` and `resolved_by` are set.** So a regression must clear both when it reopens an issue (step 4).
- **The `apps` counters only go up.** A trigger refuses any update that lowers one.
- **A revoked key stays revoked.** A trigger refuses any change to `revoked_at` or `revoked_by` once set.
- **Hourly counts fall exactly on the hour**, checked in epoch seconds so the session's time zone doesn't matter.
- **App keys are stored as HMAC-SHA256** with `KEY_HASH_SECRET`, plus an 8-character display prefix. The plain key (`oek_` + 43 characters) is shown once and never stored (`errors/keys.py`). `KEY_PATTERN` is anchored, and `is_well_formed` is the check to use.

## Roles and the audit log

Roles are created outside Django: locally by the init file, in production by an admin (a runbook in step 10). The grants migration (`access/migrations/0001_grants.py`) stops if a role is missing or its name isn't plain.

| Role | May do (columns only where it needs them) |
|---|---|
| owner | Runs migrations. Has no access to the audit tables once `secure_database` has run |
| receiver | **apps:** read id, name, active and the counters; raise the counters. **app_keys:** read id, app, environment, hash, revoked_at. **issues:** insert new ones; read and update only what a report changes (count, last seen, status, resolved and regressed fields). **events:** insert contract fields (never `received_at`); read only id, app, environment and event_id for `ON CONFLICT` |
| screens | Read everything except key hashes. Add apps and keys, and revoke keys. Change issue status. Write alert rules. Add audit rows: action, object, outcome, request ID and client IP only |
| worker | Read the issue, app and event columns the jobs need (not frames, route or task). Write hourly counts and the alert log's send status. Read the audit log and add exports |
| cleanup | Read ids and times, and delete, on events, issues, hourly counts and the alert log. Nothing on apps, keys or the audit tables, not even reading |
| readonly | Read everything except key hashes |
| audit owner | NOLOGIN. Owns the audit tables and their trigger functions |

- **Checked exactly.** No role can delete apps or keys, and only the receiver can read key hashes. `tests/test_audit_and_access.py` holds the full map, checks every role's table and column privileges against it exactly, and checks that every table is in it. It also runs the receiver's step 4 write and a worker rollup as those roles.
- **Database access.** Only the tracker's roles may connect to the database. Nobody may create temporary tables.
- **Actor from the session.** Audit rows take their actor and time from the database session, never from the insert. Step 8's middleware calls `audit.actor.set_actor` once per request transaction, from the authenticated Identity session. A row inserted without it is refused, and screens can't write the actor or time columns.

**The audit tables are append-only, and the migration role can't undo that.**

- **Privileges.** No role holds UPDATE, DELETE or TRUNCATE on them.
- **Triggers.** Triggers refuse all three for everyone, including their owner.
- **Ownership.** `secure_database` gives the tables and the trigger functions to the NOLOGIN audit owner. The migration role then can't drop or disable the triggers, replace the functions, drop the tables, grant anything on them, or become their owner.
- **The database belongs to the admin.** It must not be owned by the migration role, because a database or schema owner could drop everything. `secure_database` refuses to run until it isn't.
- **Undoing the migrations.** Undoing the audit migrations is refused while the tables hold rows. After `secure_database`, it fails anyway because the migration role no longer owns them.

Tests check all of this, including that the triggers stay enabled.

## The receiver (step 4)

`POST /api/errors/v1/events`, in the Django app `receiver/`. It has no models.

- **Modules.**
  - `contract.py`: strict JSON, schema, scrubbing and fingerprint, read from `contract/v1`;
  - `keys_lookup.py`: the key cache and lookup;
  - `ratelimit.py`: the Redis bucket;
  - `store.py`: every SQL statement, on the role-checked cursor that all services share (`config/database.py`);
  - `views.py`: the checks in the contract's order.
- **Serving it.** On its own: `gunicorn config.wsgi_receiver:application` from `tracker/`, with `TRACKER_DB_USER` set to the receiver role. Inside another Django project: include `receiver.urls`.
  - gunicorn reads `tracker/gunicorn.conf.py`. It sets threaded workers (`gthread`), because the default `sync` worker can't keep connections alive. It also sets request-line and header limits, worker timeouts and no access log.
  - It keeps gunicorn's own start, stop and worker lines, and replaces every other line gunicorn writes with fixed text, since those can quote the request line, a header name or the client's address.
  - In a container, pass `--bind 0.0.0.0:8000` and `--no-control-socket`, as `docker/receiver/Dockerfile` does. The config file sets no address, and gunicorn's admin socket is on by default though nothing uses it.
  - Each thread holds its own database connection, so workers × threads counts in the connection budget.
- **Database role.** The receiver refuses to work as any role but `TRACKER_ROLE_RECEIVER`. The role is read with the statement timeout in each transaction, at no extra round trip. Under another role it answers 503 and logs `WrongRole`.
- **When the database stops answering.** A database whose packets stop arriving, through a dead route, a failover or a dropped connection, gives 503 within the catcher's 10 seconds, not after the operating system's minutes.
  - A new connection gives up after 2 seconds (`connect_timeout`).
  - An open, kept-alive connection whose path died is ended mid-request by a 5-second TCP user timeout. When idle, TCP keepalives start probing after 5 s, and Linux drops it about 6 s after its path died. That idle path is configured but not live-tested.
  - A request on such a connection gets 503 after about 7 seconds: 5 for Django's health check, 2 to reconnect.
  - A live test runs the receiver in its own network namespace and drops every packet while a connection is open (`tests/frozen_network.py`).
- **Redis outages.** After a failure the rate limiter decides without Redis for 5 seconds, failing open or closed as set, so a stalled Redis doesn't slow every report.
- **Host names** aren't checked: nothing reads `Host`, as there is no middleware and no absolute URL. The load balancer checks them (step 10).
- **Keys (S7).** A missing or malformed key (`keys.is_well_formed`) gets 401 without the database. Otherwise the key is found by one SQL equality on its HMAC, with `revoked_at IS NULL` and the app active. Only found keys are cached, under their HMAC, and a cache hit is confirmed with `hmac.compare_digest`. A lookup the database can't answer gets 503, never 401. `hash_key` has one scheme today; add a switch on `hash_scheme` before rotating `KEY_HASH_SECRET`.
- **A cached key while the database is down.** It still gets past the key check, so an invalid report gets 400 and the failed counter update is logged. A key that isn't cached gets 503, as the HTTP cases expect.
- **The write.** Parameterised raw SQL as the receiver role, never the ORM's `create` or `save`, which the column grants refuse. One transaction locks the issue, then the app. A duplicate `event_id` rolls everything back and still answers 202. A resolved issue reopens and clears its resolved fields; an ignored one stays ignored. `last_seen` never moves back.
- **Counted 400s.** `invalid_report` and `app_mismatch` add 1 to the counter of the **key's** app, in their own statement. If that fails, the failure is logged and the answer stays 400.
- **Errors.** A database error, or any unexpected exception, gets 503 `unavailable`.
- **Logging (S8).** One fixed line per request: status, code, key id, the key's app, latency, and a request ID the receiver makes (`X-Request-ID`). A database error is logged as the driver's class, its SQLSTATE and the constraint name, never its text ("Failing row contains …"). Django's request, security, server and SQL loggers are dropped, because they would show paths, `Host` values or parameters.
- **Tests.**
  - Every manifest payload, HTTP case, and fingerprint and truncation vector runs in process as `tracker_receiver`.
  - They run again live, over sockets to gunicorn logged in as the receiver role, with a second server on a closed port for real database-down cases.
  - The live tests also scan every table and the server log for private strings, and cover concurrency.

## Known limits

- **gunicorn answers a non-numeric `Content-Length` itself.** Its own HTML 400 comes before the receiver runs, so the status matches the contract but the body isn't the contract's envelope. A load balancer may do the same. The catcher drops any 4xx other than 401 and 429, so it behaves the same either way. The live test checks the status only for that case.
- **A hung Postgres server can still hold a thread.** If the Postgres process stops answering but its host still acknowledges packets, TCP sees nothing wrong. An open connection's health check then waits, and the statement timeout can't help, because the server enforces it. New connections still give up after 2 seconds. Monitoring in step 10 should catch a hung database.
- **gunicorn's log keeps only an error's class.** Its log filter withholds every line but gunicorn's own lifecycle lines, so an unexpected error in gunicorn shows as `gunicorn error: details withheld (ImproperlyConfigured)`, with no traceback. That includes a worker that fails to start. The settings checks print their own safe message, which names the variable. A failure without one, such as a contract file that won't load, needs the receiver started by hand with the same environment to see it.
- **gunicorn can't time out slow clients.** One that sends its headers or body slowly holds a thread until it finishes or disconnects. In production a proxy or load balancer must buffer requests and time out slow clients (step 10). gunicorn also answers an over-long request line (414) and too many or too-long headers (400) itself.
- **Unknown keys each cost a database lookup.** The per-key rate limit can't apply to a key that doesn't exist, so a flood of random well-formed keys competes with real reports. A per-IP limit or WAF must be in front before any public endpoint (team question 1.4 in `docs/decisions/team-questions.md`).
- **One issue is a serial point.** Reports for the same issue queue on its row lock (about 100 to 120 a second locally; see the load test). The per-key rate limit keeps one key well below that.

- **Local role memberships.** The local migration role can become screens or worker, so it can add audit rows or exports with any actor, though never change or delete them. Those memberships exist only for tests and are marked never to be copied to production. More generally, any role allowed to add audit rows can set the session actor itself. The trigger stops code from writing the wrong actor by mistake, not a compromised screens service; Identity login and the screens role's credentials are the control there.
- **Fixed local passwords (S12).** The local passwords in `docker/postgres/init/01-roles.sql` and `.env.example` are fixed and public in git. They're for a local, loopback-only database and must never be reused elsewhere. The settings refuse `local-only` and `test-only` secrets off loopback, but not database passwords, which belong to the deployment.
- **CREATEDB locally (S12).** The local migration role has CREATEDB so tests can make their own databases. In production it shouldn't have it.
- **Admin rights for audit changes.** After `secure_database`, changing the audit tables needs the admin. That's by design.
- **Pinned search path.** Every tracker function pins `search_path = pg_catalog, pg_temp`, so nothing placed in `public` can stand in for a built-in it calls.
- **Image pinned by tag, not digest.** `compose.yaml` pins `postgres:18.7` by tag. The tag could be re-pushed with different contents. Pin by digest when an image registry or deployment pipeline is chosen (step 10).
- **What the admin can still do.** A superuser or the host's admin can still change anything. The 6-year guarantee is the write-once S3 Object Lock export in step 6, not the database.
- **Export gaps.** Audit row IDs can commit out of order, so step 6's export must leave a lag or lock, so it doesn't skip rows.

## Notes for tests

- **The frozen-network test** (`test_an_open_connection_whose_network_dies_gives_unavailable_in_time`) runs the receiver in its own network namespace. It needs unprivileged user namespaces (`unshare -rn`), `ip`, and `tc` with netem. This WSL machine has them. Docker's default seccomp profile and Ubuntu's AppArmor rule for user namespaces block them, which covers many CI runners and container builds.
  - Without them the test fails, with the probe's own error. It skips, showing that reason, only when `TRACKER_REQUIRE_NETNS=0` is set: a deliberate choice for a CI job that can't run it.
  - Its harness is tested in `tests/test_frozen_network_harness.py`.
  - Its time limit leaves about 2 s of margin (7 s against 9 s). If it ever flakes on a busy machine, widen it to 9.5 s. Without the fix the request takes 20 s or more, so the test still means something.
- **The gunicorn config tests** load `gunicorn.conf.py` as gunicorn does, so a misspelt setting fails them. They use gunicorn internals (`WSGIApplication`, `load_config_from_file`), and they skip module-level names by hand. A gunicorn upgrade, or a new lower-case helper in the config, may need the test updated. gunicorn is pinned in `tracker/requirements.txt`.
- **Production layout.** The harness gives the test database to the admin and runs `secure_database` on it, as in production. At the end it hands the database back so Django can drop it.
- **Acting as a role.** Privilege tests switch role with `SET LOCAL ROLE` inside the test's rolled-back transaction. The switch happens before anything that may fail, so a failed switch can't pass as a refusal. Assertions match `permission denied for table`. The local init file gives the owner `SET TRUE, INHERIT FALSE` membership in the five app roles (not the audit owner). Production doesn't need it.
- **Audit rows in tests** are written the way the app will write them: as screens, with the actor set for the transaction (`helpers.an_audit_row`). The migration role can't read them, so read them back as `readonly`.
- **Tests that really commit** (the concurrency tests) must name their apps with `available_apps=COMMITTING_APPS`. Django's reset afterwards would otherwise truncate the audit tables, and the triggers refuse that.
- **Stuck threads.** `run_together` fails if any connection is still running after 30 s, instead of checking partial results.
- **Constraint tests** use `helpers.refused`, which sets constraints to immediate so foreign keys checked at commit can't hide a violation.
- **Fake data only.** A test scans the tracker and docker folders for emails, SSNs, phone numbers and IP addresses that aren't fake.
