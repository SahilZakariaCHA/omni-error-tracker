# Omni Error Tracker

Stack: Django, Celery + Redis, Postgres (not RDS), ECS + Terraform. No HTMX. No Sentry SDK or DSN.

Rules
- Never run git push. Work stays on local branches; Sahil pushes and opens PRs.
- Reports follow the v1 contract only. Never add error messages, local variables,
  request bodies, headers, cookies, real URLs or user details.
- Use only fake PHI in tests. Never paste real patient data into prompts or fixtures.
- Web or docs searches use generic terms only. Never paste Omni code, file paths
  or error details into external search tools.
- Alerts carry only app, error type and a link.
- Audit log is never deleted by cleanup jobs (6-year retention).
- Each step needs passing tests before it is merged.
