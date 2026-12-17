# Contract changelog

## v1 (not yet released)

- First version: report schema, protocol, fingerprint, scrub rules and fixtures.
- Adds two optional fields to the original build plan list: `event_id`, to drop duplicate retries, and `task`, the Celery task name.
- Adds 503 `unavailable` to the original response codes.
- The receiver records scrubbed reports with a `scrubbed` flag on the event and a `scrubbed_count` per app.
