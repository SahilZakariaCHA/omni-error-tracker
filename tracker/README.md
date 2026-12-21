# Tracker (server side)

The Django project for the error tracker. Step 3 builds the database schema only. The receiver comes in step 4, jobs in step 6, alerts in step 7 and screens in step 8. Plan and decisions: `docs/plans/step-3.md`. Design: `docs/design/system-design.md`, section 2.

It targets **Postgres 18** and uses core Postgres only: no extensions, nothing tied to a host. A test checks the server's major version against `EXPECTED_PG_MAJOR`.

## Running it locally

```
cp .env.example .env                       # fake local values; .env is git-ignored
docker compose up -d --wait postgres       # Postgres 18.7 on 127.0.0.1:55432
uv pip install --python .venv/bin/python -r requirements-dev.txt
cd tracker && ../.venv/bin/pytest          # tracker tests (needs Postgres)
cd .. && .venv/bin/pytest                  # contract and catcher tests (no database)
```

The tracker tests run separately from the root suite. The catcher's tests configure Django their own way, and one process can configure Django only once. The root `pytest.ini` turns the Django plugin off.

If Postgres isn't reachable, the tracker run stops at once and says how to start it. It never skips, so a pass always means the database was tested.

Coverage: `cd tracker && ../.venv/bin/pytest --cov=. --cov-config=.coveragerc --cov-fail-under=80`.

The first start runs `docker/postgres/init/01-roles.sql`, which creates the roles and the `tracker` database. It runs only on an empty volume. After changing it, run `docker compose down -v` (this deletes local data) and start again.

## Settings

Read from the environment by `config/settings/base.py`. A missing value stops start-up with the variable's name, never a value. `config/settings/test.py` fills in fake local values.

| Variable | Meaning |
|---|---|
| `DJANGO_SECRET_KEY` | Django's secret |
| `KEY_HASH_SECRET` | Secret for the HMAC that stores app keys; kept apart from Django's |
| `TRACKER_DB_NAME`, `_USER`, `_PASSWORD`, `_HOST`, `_PORT` | Connection (defaults: `tracker`, host `127.0.0.1`, port `5432`) |
| `TRACKER_ROLE_<ROLE>` | Name of each database role, if not `tracker_<role>` |
| `EXPECTED_PG_MAJOR` | Postgres major version every environment must run (default 18) |
| `CONTRACT_V1_DIR` | The contract files, read in place (default `contract/v1`) |

## Tables

| App | Tables |
|---|---|
| `errors` | `apps`, `app_keys`, `issues`, `events`, `issue_hourly_counts` |
| `alerts` | `alert_rules`, `alert_log` |
| `audit` | `audit_log`, `audit_exports` |
| `access` | no tables: the grants below |

What the database itself enforces:

- **One issue per (app, environment, fingerprint)**, and one event per (app, environment, event_id) when there is an event_id. The receiver relies on both through `ON CONFLICT`.
- **An event always matches its issue.** It references (issue, app, environment) together, checked at once, and an issue that still has events can't be deleted.
- **Allowed values.** Environments come from the contract, and statuses and kinds from fixed lists. App names follow the contract's pattern, fingerprints are `v1:` plus 64 hex characters, and key hashes are 64 hex characters.
- **An issue is resolved exactly when `resolved_at` and `resolved_by` are set.** So a regression must clear both when it reopens an issue (step 4).
- **The `apps` counters only go up.** A trigger refuses any update that lowers one.
- **Frames are a JSON array of at most 50.** Hourly counts fall exactly on the hour (checked in epoch seconds, so the session's time zone doesn't matter).
- **App keys are stored as HMAC-SHA256** with `KEY_HASH_SECRET`, plus an 8-character display prefix. The plain key (`oek_` + 43 characters) is shown once and never stored (`errors/keys.py`).

## Roles and the audit log

Roles are created outside Django: locally by the init file, in production by ops (a runbook in step 10). The grants migration (`access/migrations/0001_grants.py`) stops with the missing role's name if one doesn't exist.

| Role | May do |
|---|---|
| owner | Owns the schema and runs migrations |
| receiver | Read apps and keys; raise the `apps` counters only; read, insert and update issues; insert events (and read only their id, app, environment and event_id, which `ON CONFLICT` needs) |
| screens | Read everything; add apps and keys, and revoke keys; change issue status; write alert rules; add to the audit log |
| worker | Read what jobs need; write hourly counts and the alert log; add audit exports |
| cleanup | Read and delete events, issues, hourly counts and alert log rows; empty an alert's issue. Nothing on apps, keys or the audit tables, not even reading |
| readonly | Read everything |

No role can delete apps or keys. `tests/test_audit_and_access.py` holds the full map and checks every role's privileges against it exactly. It also checks that every table appears in the map.

The audit tables are **append-only, even for the owner**. No other role holds UPDATE, DELETE or TRUNCATE on them, and triggers refuse all three for everyone. Undoing that migration is refused while either table has rows. The owner could still drop the triggers in a new migration, so the real 6-year guarantee is the write-once export in step 6.

## Notes for tests

- **Acting as a role.** Privilege tests switch role with `SET LOCAL ROLE` inside the test's rolled-back transaction. The local init file lets the owner do that (`SET TRUE, INHERIT FALSE`, so the owner gains no privileges). Production doesn't need that membership.
- **Tests that really commit** (the concurrency tests) must name their apps with `available_apps=COMMITTING_APPS`. Django's reset afterwards would otherwise truncate the audit tables, and the triggers refuse that.
- **Constraint tests** use `helpers.refused`, which sets constraints to immediate so foreign keys checked at commit can't hide a violation.
- **Fake data only.** A test scans the tracker and docker folders for emails, SSNs, phone numbers and IP addresses that aren't fake.
