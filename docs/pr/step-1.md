# Step 1: v1 report contract

Merged into `main` as `8743762` on 2026-12-17.

## Summary

Defines what an error report may contain and how the receiver answers, so the catcher (step 2) and the receiver (step 4) can both be tested against the same files. There is no catcher or receiver code in this step.

The point of the contract is that patient data has no field to travel in. Reports never carry error messages, local variables, request bodies, headers, cookies, real URLs or user details.

Full contract: [`contract/README.md`](../../contract/README.md).

## Commits

| Commit | Subject |
|---|---|
| `e855b0d` | feat: add v1 error report contract |
| `5663e9c` | fix: match duplicate reports per environment |
| `a18453d` | docs: note step 2 config, step 4 invalid_report count, step 7 alert proposal |

## What's in it

| Path | Purpose |
|---|---|
| `contract/v1/report.schema.json` | Allowed fields and formats (JSON Schema, draft 2020-12). Unknown fields are rejected at every level |
| `contract/v1/protocol.json` | Key header, limits, response codes, fingerprint, duplicate and scrub rules |
| `contract/v1/fixtures/` | Good, bad, oversized and fake-PHI reports, HTTP cases, fingerprint and truncation vectors |
| `contract/tools/` | Scripts that rebuild the fixtures |
| `contract/tests/` | Checks that the schema, protocol and fixtures agree |
| `contract/CHANGELOG.md` | v1 changes from the original build plan |

### Report fields

Required: `app`, `environment`, `error_type`, `route` (the resolver pattern, never the real URL), `timestamp`, `frames` (at most 50, crash first, with `file`, `function`, `line`, `in_app`).

Optional, added to the build plan's list:

- `event_id`: a random UUIDv4 made once per report and reused on every retry, so the receiver can drop duplicate retries.
- `task`: the registered Celery task name, never its arguments or ID.

### Protocol

- `POST /api/errors/v1/events`, key in `X-Omni-Error-Key`. Each key belongs to one app in one environment.
- Checks run in a fixed order, and the first failure decides the answer: 401, 429 (with `Retry-After` of 1–60 s), 400, 413, `invalid_json`, `invalid_report`, `app_mismatch`, duplicate, then 202.
- 503 `unavailable` added for a database outage. The receiver never answers 401 for a key it couldn't look up, because the catcher would pause for 5 minutes.
- Response bodies never echo a submitted value, a field name or a validator message.
- The catcher's reactions: 202 done; 401 drop and pause 5 minutes; 429 wait and retry; other 4xx drop; 5xx and network errors back off and retry. At most 3 attempts in all.

### Duplicates, scrubbing and fingerprint

- **Duplicates** are unique on `(app, environment, event_id)` (fixed in `5663e9c`, so a staging report can't block a production one). The first stored wins, enforced by a database constraint.
- **Scrubbing:** the catcher and receiver apply the same `protocol.json` rules. A scrubbed report is still accepted. The receiver flags the event and counts it per app in a counter that retention cleanup doesn't touch.
- **Fingerprint:** computed by the receiver after scrubbing, from the error type and the first 3 distinct in-app frames (falling back to all frames, then to the type alone), without line numbers. Stored as `v1:` plus a SHA-256.
- **Truncation** keeps the fingerprint's frames, so it never changes the fingerprint. The largest valid report is 20,139 bytes, under the 32,768 limit.

## Known gaps

Recorded in the contract README under "What scrubbing can't catch":

- Patient names in class, function, file or task names look like ordinary text. Fixtures for these are marked `known_gap`; they pass because nothing stops them, not because they're safe. This is for the step 9 review.
- Usernames used as folder names inside a project, such as `src/jane/`.
- Runs of 7 or 8 digits in `file` (allowed for Django migration dates), and shorter or unusual numbers.
- `event_id`, `line` and `timestamp` are checked for format only.
- A Django app named `home` with an uncommon subfolder is redacted and counted.

Open for step 4: the contract doesn't define what a "malformed" key looks like.

## Test plan

- [x] `.venv/bin/pytest contract/tests`: 495 tests (schema, protocol, payloads, vectors, generators).
- [x] Regenerating the fixtures with the scripts in `contract/tools/` gives the committed files.
- [x] Fixtures use fake data only: SSNs starting `000`, phones 555-01xx, `example.com`.
- [ ] Compliance sign-off on the field list before v1 is released (the changelog still says "not yet released").
