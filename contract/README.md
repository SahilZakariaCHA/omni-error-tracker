# Error report contract, v1

This folder defines what an error report may contain and how the receiver answers. The catcher (build plan step 2) and the receiver (step 4) are both tested against these files. There is no catcher or receiver code here.

The point of the contract is that patient data has no field to travel in. **Never add error messages, local variables, request bodies, headers, cookies, real URLs or user details.**

| File | Purpose |
|---|---|
| `v1/report.schema.json` | The allowed fields and their formats (JSON Schema, draft 2020-12) |
| `v1/protocol.json` | Header name, limits, response codes, fingerprint, duplicate and scrub rules |
| `v1/fixtures/` | Sample reports and expected results |
| `tools/` | Scripts that rebuild the fixtures |
| `tests/` | Checks that all of the above agree |

Read limits and patterns from these files. Don't retype them in code.

## Fields

All fields are required except `event_id` and `task`. Unknown fields are rejected at every level.

| Field | Rule |
|---|---|
| `app` | Lowercase name with hyphens. Must match the key. |
| `environment` | `production`, `staging` or `development`. Must match the key. |
| `error_type` | Class name with its module. Builtins stay bare: `ValueError`. `UnknownError` if it doesn't fit. |
| `event_id` | Optional. Random lowercase UUIDv4, made once per report and **reused on every retry**. Never derived from request, user or record data. Leave it out rather than sending `null`. |
| `task` | Optional. Registered Celery task name, with the same format as `error_type`. `UnknownTask` if it doesn't fit. `null` or absent outside Celery. Never the task's arguments or ID. |
| `route` | The URL resolver's pattern, never the real URL. See below. |
| `timestamp` | When the error was caught: UTC, milliseconds, ending in `Z`. The receiver also rejects impossible dates such as 30 February. It is the sender's clock, so the receiver stores its own received time and uses that for retention. |
| `frames` | At most 50. `frames[0]` is where the error was raised, so Python tracebacks are reversed. May be empty. |

Only the final exception of a chain is reported. A logged error with no exception attached is not reported, because only its message would be left.

### `route`

- Starts with `/`, with converters dropped: `<int:id>` becomes `<id>`. Regex groups become `<name>`, or `<var>` if unnamed.
- `null` for Celery tasks, errors outside a request, unresolved URLs, and anything that doesn't fit. **Never fall back to the real path.**
- Segments without letters are rejected, which blocks numeric IDs, SSNs and dates. A genuine route such as `/edi/837/` is therefore sent as `null`.

### Frames

| Field | Rule |
|---|---|
| `file` | Relative module path with forward slashes, such as `billing/views.py`. **Never absolute, and never containing a username.** |
| `function` | Python's `co_name`. |
| `line` | Line number, or `null` if unknown. |
| `in_app` | `true` only for files under the project root and outside the virtualenv, `site-packages` and the standard library. |

To build `file`, the catcher strips the longest matching import root (project root, `site-packages` or standard library). If none matches, it sends `<redacted>`, never the original path. `<redacted>` also replaces a `file` or `function` that doesn't fit the format.

## Sending a report

`POST /api/errors/v1/events` with the key in `X-Omni-Error-Key`. Each key belongs to one app in one environment.

The receiver checks in this order, and the first failure decides the answer:

| # | Check | Answer |
|---|---|---|
| 1 | Key is missing, malformed, unknown or revoked | 401 `unauthorized`, with the same body in every case |
| 2 | Key is over its rate limit | 429 `rate_limited` with `Retry-After`, 1 to 60 seconds |
| 3 | `Content-Length` is missing or invalid, or the body is chunked | 400 `bad_request` |
| 4 | `Content-Length` is over 32,768 | 413 `report_too_large`, without reading the body |
| 5 | Not `application/json` in UTF-8, or compressed | 400 `bad_request` |
| 6 | Not strict JSON | 400 `invalid_json` |
| 7 | Fails the schema, or the date is impossible | 400 `invalid_report` |
| 8 | App or environment doesn't match the key | 400 `app_mismatch` |
| 9 | Same app, environment and `event_id` already stored | 202, nothing stored or counted |
| 10 | Scrubbed, fingerprinted and saved | 202 |

**Database unavailable:** looking up the key is the first step that needs the database. If it is down, a missing or malformed key still gets 401, and everything else gets 503 `unavailable`. Never answer 401 for a key that couldn't be looked up, because the catcher would stop sending for 5 minutes.

Strict JSON means UTF-8 without a byte order mark, no duplicate keys, no `NaN` or `Infinity`, no numbers with a decimal point or exponent, and at most 32 levels of nesting. The report object itself is level 1. Python's `json.loads` allows most of these by default, so they need explicit checks. Decode the body as UTF-8 first, because `json.loads` on bytes also accepts UTF-16. Treat any parser error as `invalid_json`, including a recursion error.

The rate limit itself is receiver configuration, not part of the contract.

### Response bodies

Success is `{"success": true, "data": null, "error": null}`. A failure has `success` set to `false` and `error` set to one of the codes above.

**Never return or log a submitted value, a field name or a validator message.** An unknown field's name could be a patient's name, and `jsonschema` error text includes the rejected value.

### What the catcher does

| Answer | Action |
|---|---|
| 202 | Done |
| 401 | Drop the report, pause sending for 5 minutes, log one local warning |
| 429 | Wait for `Retry-After` on the background thread, then retry |
| Any other 4xx | Drop the report, never retry |
| 5xx, timeout or connection error | Back off, then retry |

Every attempt counts, including a 429. After 3 attempts in total, drop the report.

### Truncation

The largest valid report is 20,139 bytes, so a correct catcher never gets a 413. If a stack has more than 50 frames, the catcher:

1. Scrubs the frames.
2. Keeps the frames the fingerprint uses.
3. Fills the remaining places with the frames nearest the crash.
4. Keeps the original order.

Truncation therefore never changes the fingerprint.

## Duplicates

Uniqueness is on `(app, environment, event_id)`, so a staging report can never block a production one. The first report stored wins, even if a later one differs, and the sender gets the same 202 either way. A database constraint must enforce this, because two retries can arrive at once. It lasts as long as the event is kept. Reports without an `event_id` are always stored.

## Scrubbing

The catcher and the receiver apply the same rules from `protocol.json` to `error_type`, `task`, `route`, `file` and `function`. `event_id` is not scrubbed, because a random UUID can contain long runs of digits.

| Field | Replaced with |
|---|---|
| `error_type` | `UnknownError` |
| `task` | `UnknownTask` |
| `route` | `null` |
| `file`, `function` | `<redacted>` |

A scrubbed report is accepted with 202, so the error isn't lost.

### Recording scrubbed reports

The catcher scrubs first, so when the **receiver's** scrubber changes anything, a catcher is leaking or out of date. In the same transaction as the event, the receiver:

- sets `scrubbed` to `true` on the event;
- adds 1 to that app's `scrubbed_count`, once per report however many fields changed, and never for a duplicate;
- never stores or logs the original value.

The count is stored separately from events, so retention cleanup doesn't reduce it. Placeholders already in the report don't count. `scrubbed` is set only by the receiver; a report containing it is rejected.

### What scrubbing can't catch

- **Names.** A patient's name in a class, function, file or task name, or in a real URL, looks like ordinary text. URLs are covered only because the catcher never reads them. Names in code are a known risk for the step 9 review.
- **Usernames used as folder names** inside a project, such as `src/jane/`.
- **Runs of 7 or 8 digits in `file`**, allowed because Django puts 8-digit dates in migration names.
- **Shorter or unusual numbers:** record numbers under 7 digits, phone numbers without an area code, dates with a 2-digit year or a month name.
- **`event_id`, `line` and `timestamp`**, which are checked for format only.

The home folder rule has a cost too. A Django app named `home` with a subfolder that isn't on the rule's list of common names is redacted and counted. If an app's count rises for this reason, add the folder to the list.

Fixtures for names are marked `known_gap`. They pass because nothing stops them, not because they are safe.

## Fingerprint

The receiver computes it after scrubbing:

1. Start at the crash and take the in-app frames, keeping only the first of each `(file, function)` pair.
2. Use the first 3, or fewer if that's all there is. Don't pad.
3. If there are no in-app frames, do the same with all frames. If there are no frames, use the error type alone.
4. Build compact JSON: `[mode, error_type, [[file, function], ...]]`, where mode is `in_app`, `all` or `none`.
5. Store `v1:` followed by the SHA-256 of that text in hex.

`event_id`, `task`, `route`, `timestamp`, line numbers, app and environment are not hashed. Line numbers move between releases. The same failure reached from two tasks is one issue only if the tasks share their top 3 in-app frames; the task name stays on each event. Issues are unique on `(app, environment, fingerprint)`.

## Fixtures

The committed files are the source of truth. The scripts in `tools/` rebuild them, and a test fails if the two disagree.

- `manifest.json` lists every payload with its expected `status`, `code` and schema result, what catches it, and how it looks after scrubbing. `after_scrub` maps a JSON pointer to the stored value.
- `http_cases.json` covers keys, headers and check order. Cases with `stored` send requests in order to an empty database and state what it then holds.
- `fake_phi/receiver/` holds reports with fake patient data. `fake_phi/catcher_inputs.json` holds errors for the catcher to simulate, and strings that must never leave the app. It is written by hand.
- `fingerprint/` and `truncation/` hold stacks with their expected results.

Use only fake data: SSNs starting with `000`, phone numbers 555-01xx and `example.com` addresses.

```bash
uv venv .venv && uv pip install --python .venv/bin/python -r requirements-dev.txt
.venv/bin/python contract/tools/gen_payloads.py
.venv/bin/python contract/tools/gen_http_cases.py
.venv/bin/python contract/tools/gen_vectors.py    # needs the openssl command
.venv/bin/pytest contract/tests
```

## Changing the contract

| Change | How |
|---|---|
| Add, remove or rename a field | v2 with a new URL, agreed with compliance |
| Tighten a format or limit | v2 |
| Loosen a format or limit | Allowed in v1, with a changelog entry. Deploy the receiver first |
| Change the fingerprint | New prefix. Existing issues will regroup |
