"""The alert check: which issues deserve an alert, recorded for step 7 to send (D4 to D6)."""

from collections.abc import Mapping
from datetime import datetime

from config.database import role_cursor
from jobs.schedule import ALERT_CHECK

STATEMENT_TIMEOUT_MS = 10_000


def rule_for_issue(kind: str) -> str:
    """Joins an issue `i` to the one rule of this kind that applies to it, or drops the issue.

    An app's own rule replaces the general one even when it is disabled, so `enabled` is checked only once
    the rule is chosen (D4). The kind is a name from our own code, never input.
    """
    return f"""
JOIN LATERAL (SELECT r.* FROM alert_rules r
              WHERE r.kind = '{kind}' AND r.environment = i.environment
                AND (r.app_id = i.app_id OR r.app_id IS NULL)
              ORDER BY r.app_id NULLS LAST LIMIT 1) rule ON rule.enabled
"""


# One statement, so both kinds are judged by the same snapshot. In two, a report that commits between them is
# seen by the second only: its regression alerts, and the next run announces the same report as a new issue.
#
# Both take unresolved issues that began in the last 72 hours (D5). The same check on last_seen, which is never
# earlier, is there for its index. The unique constraint, not NOT EXISTS, decides between two runs at once.
#
# A regression is stored as suppressed (D6):
# - inside its cooldown, which runs from when the last alert that wasn't suppressed was made, not from its
#   window_start: after an outage the two are far apart. It is compared as an age, because "now minus the
#   cooldown" can be a date Postgres can't hold;
# - if this statement announces the issue as new. It can't see its own rows in alert_log, so it asks new_issues;
# - if an earlier run announced it as new at or after its return: one report, one email.
RECORD_ALERTS = f"""
WITH new_issues AS (
    INSERT INTO alert_log (issue_id, rule_id, kind, window_start, status)
    SELECT i.id, rule.id, 'new_issue', i.first_seen, 'pending'
    FROM issues i {rule_for_issue("new_issue")}
    WHERE i.status = 'unresolved'
      AND i.last_seen >= COALESCE(%(now)s::timestamptz, now()) - interval '72 hours'
      AND i.first_seen >= COALESCE(%(now)s::timestamptz, now()) - interval '72 hours'
      AND NOT EXISTS (SELECT 1 FROM alert_log a
                      WHERE a.issue_id = i.id AND a.kind = 'new_issue' AND a.window_start = i.first_seen)
    ON CONFLICT (issue_id, kind, window_start) DO NOTHING
    RETURNING issue_id),
regressions AS (
    INSERT INTO alert_log (issue_id, rule_id, kind, window_start, status)
    SELECT i.id, rule.id, 'regression', i.regressed_at,
           CASE WHEN EXISTS (SELECT 1 FROM alert_log a
                             WHERE a.issue_id = i.id AND a.kind = 'regression' AND a.status <> 'suppressed'
                               AND COALESCE(%(now)s::timestamptz, now()) - a.created_at
                                   < rule.cooldown_hours * interval '1 hour')
                  OR EXISTS (SELECT 1 FROM new_issues n WHERE n.issue_id = i.id)
                  OR EXISTS (SELECT 1 FROM alert_log a
                             WHERE a.issue_id = i.id AND a.kind = 'new_issue' AND a.status <> 'suppressed'
                               AND a.created_at >= i.regressed_at)
                THEN 'suppressed' ELSE 'pending' END
    FROM issues i {rule_for_issue("regression")}
    WHERE i.status = 'unresolved'
      AND i.last_seen >= COALESCE(%(now)s::timestamptz, now()) - interval '72 hours'
      AND i.regressed_at >= COALESCE(%(now)s::timestamptz, now()) - interval '72 hours'
      AND NOT EXISTS (SELECT 1 FROM alert_log a
                      WHERE a.issue_id = i.id AND a.kind = 'regression' AND a.window_start = i.regressed_at)
    ON CONFLICT (issue_id, kind, window_start) DO NOTHING
    RETURNING status)
SELECT (SELECT count(*) FROM new_issues),
       count(*) FILTER (WHERE status = 'pending'),
       count(*) FILTER (WHERE status = 'suppressed')
FROM regressions
"""


def check_alerts(now: datetime | None = None) -> Mapping[str, int]:
    """Records an alert for each new issue, once ever, and for each time an issue came back. `now` is the database's clock."""
    with role_cursor(ALERT_CHECK.role, timeout_ms=STATEMENT_TIMEOUT_MS) as cursor:
        cursor.execute(RECORD_ALERTS, {"now": now})
        new_issues, regressions, suppressed = cursor.fetchone()
        return {"new_issues": new_issues, "regressions": regressions, "suppressed": suppressed}
