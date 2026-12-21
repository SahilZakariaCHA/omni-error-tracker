# Tracker (server side)

The Django project for the error tracker. Step 3 builds the database schema only. The receiver comes in step 4, jobs in step 6, alerts in step 7 and screens in step 8. Plan and decisions: `docs/plans/step-3.md`. Design: `docs/design/system-design.md`, section 2.

It targets **Postgres 18** and uses core Postgres only: no extensions, nothing tied to a host. A test checks the server's major version against `EXPECTED_PG_MAJOR`.

## Running it locally

```
cp .env.example .env                       # fake local values; .env is git-ignored
docker compose up -d --wait postgres       # Postgres 18.7 on 127.0.0.1:55432
uv pip install --python .venv/bin/python -r requirements-dev.txt
cd tracker && ../.venv/bin/pytest          # tracker tests (needs Postgres), coverage must stay >= 80%
cd .. && .venv/bin/pytest                  # contract and catcher tests (no database)
```

- **Separate runs.** The tracker tests run separately from the root suite. The catcher's tests configure Django their own way, and one process can configure Django only once. The root `pytest.ini` turns the Django plugin off.
- **No silent skips.** If Postgres isn't reachable, the tracker run stops at once and says how to start it. It never skips, so a pass always means the database was tested.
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
| `KEY_HASH_SECRET` | Secret for the HMAC that stores app keys. At least 32 characters, and different from `DJANGO_SECRET_KEY` |
| `TRACKER_DB_NAME`, `_USER`, `_PASSWORD`, `_HOST`, `_PORT` | Connection (defaults: `tracker`, host `127.0.0.1`, port `5432`). `_USER` is the migration role locally; each service gets its own role in step 10 |
| `TRACKER_DB_SSLMODE` | TLS to Postgres. Default `verify-full`; `verify-ca` is also allowed. Weaker modes are allowed only when the host is loopback |
| `TRACKER_ROLE_<ROLE>` | Name of each database role, if not `tracker_<role>`. Must be a plain lowercase name |
| `TRACKER_ROLE_AUDIT_OWNER` | The NOLOGIN owner of the audit tables (default `tracker_audit_owner`) |
| `TRACKER_ADMIN_USER`, `TRACKER_ADMIN_PASSWORD` | Read only by `secure_database` and the test harness, never by the running app |
| `EXPECTED_PG_MAJOR` | Postgres major version every environment must run (default 18) |
| `CONTRACT_V1_DIR` | The contract files, read in place (default `contract/v1`) |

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

## For step 4 (receiver)

- **Key lookup (S7).** Reject a malformed key with `keys.is_well_formed` before any database work. Then look the key up by a single SQL equality on `key_hash`, with `revoked_at IS NULL`. If a later step compares hashes in Python, for example against a cache, use `hmac.compare_digest`. `hash_key` has one scheme today; add a switch on `hash_scheme` before rotating `KEY_HASH_SECRET`. Never log or show the full hash or the key.
- **Write with raw SQL, not the ORM.** `Event.objects.create` and `Model.save()` are refused under the receiver's column grants. Django reads back `db_default` columns (`received_at`) the receiver may not read, and `save()` writes every column. Use parameterised raw SQL, or `update(...)` / `save(update_fields=...)` on granted columns only. A test pins this.
- **Database errors in logs (S8).** A refused row's Postgres error can include the row's values ("Failing row contains (…)"), meaning frames, route, task or `key_hash`. Log only the exception class, the SQLSTATE and `error.diag.constraint_name`, never `str(error)`. Never return it in a response either. Step 4 needs a test that a refused report leaves no row values in the logs.

## Known limits

- **Local role memberships.** The local migration role can become screens or worker, so it can add audit rows or exports with any actor, though never change or delete them. Those memberships exist only for tests and are marked never to be copied to production. More generally, any role allowed to add audit rows can set the session actor itself. The trigger stops code from writing the wrong actor by mistake, not a compromised screens service; Identity login and the screens role's credentials are the control there.
- **Fixed local passwords (S12).** The local passwords in `docker/postgres/init/01-roles.sql` and `.env.example` are fixed and public in git. They're for a local, loopback-only database and must never be reused elsewhere. The settings refuse `local-only` and `test-only` secrets off loopback, but not database passwords, which belong to the deployment.
- **CREATEDB locally (S12).** The local migration role has CREATEDB so tests can make their own databases. In production it shouldn't have it.
- **Admin rights for audit changes.** After `secure_database`, changing the audit tables needs the admin. That's by design.
- **Pinned search path.** Every tracker function pins `search_path = pg_catalog, pg_temp`, so nothing placed in `public` can stand in for a built-in it calls.
- **Image pinned by tag, not digest.** `compose.yaml` pins `postgres:18.7` by tag. The tag could be re-pushed with different contents. Pin by digest when an image registry or deployment pipeline is chosen (step 10).
- **What the admin can still do.** A superuser or the host's admin can still change anything. The 6-year guarantee is the write-once S3 Object Lock export in step 6, not the database.
- **Export gaps.** Audit row IDs can commit out of order, so step 6's export must leave a lag or lock, so it doesn't skip rows.

## Notes for tests

- **Production layout.** The harness gives the test database to the admin and runs `secure_database` on it, as in production. At the end it hands the database back so Django can drop it.
- **Acting as a role.** Privilege tests switch role with `SET LOCAL ROLE` inside the test's rolled-back transaction. The switch happens before anything that may fail, so a failed switch can't pass as a refusal. Assertions match `permission denied for table`. The local init file gives the owner `SET TRUE, INHERIT FALSE` membership in the five app roles (not the audit owner). Production doesn't need it.
- **Audit rows in tests** are written the way the app will write them: as screens, with the actor set for the transaction (`helpers.an_audit_row`). The migration role can't read them, so read them back as `readonly`.
- **Tests that really commit** (the concurrency tests) must name their apps with `available_apps=COMMITTING_APPS`. Django's reset afterwards would otherwise truncate the audit tables, and the triggers refuse that.
- **Stuck threads.** `run_together` fails if any connection is still running after 30 s, instead of checking partial results.
- **Constraint tests** use `helpers.refused`, which sets constraints to immediate so foreign keys checked at commit can't hide a violation.
- **Fake data only.** A test scans the tracker and docker folders for emails, SSNs, phone numbers and IP addresses that aren't fake.
