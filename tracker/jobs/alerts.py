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


def check_alerts(now: datetime | None = None) -> Mapping[str, int]:
    """Records an alert for each new issue, once ever. `now` is the database's clock."""
    return {"new_issues": _record_new_issues(now)}


def _record_new_issues(now: datetime | None) -> int:
    with role_cursor(ALERT_CHECK.role, timeout_ms=STATEMENT_TIMEOUT_MS) as cursor:
        cursor.execute(NEW_ISSUES, {"kind": "new_issue", "now": now})
        return cursor.rowcount
