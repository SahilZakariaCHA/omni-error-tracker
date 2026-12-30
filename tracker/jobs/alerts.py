"""The alert check: which issues deserve an alert, recorded for step 7 to send (D4 to D6)."""

from collections.abc import Mapping
from datetime import datetime

from config.database import role_cursor
from jobs.schedule import ALERT_CHECK

# Joins an issue `i` to the one rule that applies to it, or drops the issue. An app's own rule replaces the
# general one even when it is disabled, so `enabled` is checked only once the rule is chosen (D4).
RULE_FOR_ISSUE = """
JOIN LATERAL (SELECT r.* FROM alert_rules r
              WHERE r.kind = %(kind)s AND r.environment = i.environment
                AND (r.app_id = i.app_id OR r.app_id IS NULL)
              ORDER BY r.app_id NULLS LAST LIMIT 1) rule ON rule.enabled
"""

STATEMENT_TIMEOUT_MS = 10_000

# Unresolved issues that began in the last 72 hours (D5). The same check on last_seen, which is never earlier,
# is there for its index. The unique constraint, not NOT EXISTS, decides between two runs at once.
NEW_ISSUES = f"""
INSERT INTO alert_log (issue_id, rule_id, kind, window_start, status)
SELECT i.id, rule.id, %(kind)s, i.first_seen, 'pending'
FROM issues i {RULE_FOR_ISSUE}
WHERE i.status = 'unresolved'
  AND i.last_seen >= COALESCE(%(now)s::timestamptz, now()) - interval '72 hours'
  AND i.first_seen >= COALESCE(%(now)s::timestamptz, now()) - interval '72 hours'
  AND NOT EXISTS (SELECT 1 FROM alert_log a
                  WHERE a.issue_id = i.id AND a.kind = %(kind)s AND a.window_start = i.first_seen)
ON CONFLICT (issue_id, kind, window_start) DO NOTHING
"""


# The same for issues that came back, but a regression inside its cooldown is stored as suppressed (D6). The
# cooldown runs from when the last alert that wasn't suppressed was made, not from its window_start: after an
# outage the two are far apart. Compared as an age, because "now minus the cooldown" can be a date Postgres can't hold.
REGRESSIONS = f"""
INSERT INTO alert_log (issue_id, rule_id, kind, window_start, status)
SELECT i.id, rule.id, %(kind)s, i.regressed_at,
       CASE WHEN EXISTS (SELECT 1 FROM alert_log a
                         WHERE a.issue_id = i.id AND a.kind = %(kind)s AND a.status <> 'suppressed'
                           AND COALESCE(%(now)s::timestamptz, now()) - a.created_at
                               < rule.cooldown_hours * interval '1 hour')
            THEN 'suppressed' ELSE 'pending' END
FROM issues i {RULE_FOR_ISSUE}
WHERE i.status = 'unresolved'
  AND i.last_seen >= COALESCE(%(now)s::timestamptz, now()) - interval '72 hours'
  AND i.regressed_at >= COALESCE(%(now)s::timestamptz, now()) - interval '72 hours'
  AND NOT EXISTS (SELECT 1 FROM alert_log a
                  WHERE a.issue_id = i.id AND a.kind = %(kind)s AND a.window_start = i.regressed_at)
ON CONFLICT (issue_id, kind, window_start) DO NOTHING
RETURNING status
"""


def check_alerts(now: datetime | None = None) -> Mapping[str, int]:
    """Records an alert for each new issue, once ever, and for each time an issue came back. `now` is the database's clock."""
    return {"new_issues": _record_new_issues(now), **_record_regressions(now)}


def _record_new_issues(now: datetime | None) -> int:
    with role_cursor(ALERT_CHECK.role, timeout_ms=STATEMENT_TIMEOUT_MS) as cursor:
        cursor.execute(NEW_ISSUES, {"kind": "new_issue", "now": now})
        return cursor.rowcount


def _record_regressions(now: datetime | None) -> dict[str, int]:
    with role_cursor(ALERT_CHECK.role, timeout_ms=STATEMENT_TIMEOUT_MS) as cursor:
        cursor.execute(REGRESSIONS, {"kind": "regression", "now": now})
        statuses = [status for (status,) in cursor.fetchall()]
        return {"regressions": statuses.count("pending"), "suppressed": statuses.count("suppressed")}
