"""The spike check: which issues have far more events than usual at this time of day (section 5 of the step 6 plan).

It only finds them, and records nothing. A new or returned issue has quiet days behind it that say nothing
about its usual rate, so the start point (phase 6b) must come before any alert, and so must complete counts (6c).
"""

from datetime import datetime
from decimal import Decimal
from typing import NamedTuple

from config.database import role_cursor
from jobs.alerts import RULE_FOR_ISSUE
from jobs.schedule import SPIKE_CHECK

STATEMENT_TIMEOUT_MS = 30_000

# The last 60 minutes usually span two clock hours. Each has its own median over the 7 days before, and the
# higher is the baseline, so a busy hour that begins or ends is not a spike. An hour with no stored count was
# quiet. Days are 24 hours: '1 day' follows the session's time zone, and can be 23 or 25. The median of whole
# numbers is exact as numeric; as the float it comes as, a multiple of it can miss its own boundary.
SPIKES = f"""
WITH recent AS (
    SELECT issue_id, count(*) AS events FROM events
    WHERE received_at > COALESCE(%(now)s::timestamptz, now()) - interval '1 hour'
      AND received_at <= COALESCE(%(now)s::timestamptz, now())
    GROUP BY issue_id)
SELECT i.id, rule.id, recent.events, usual.baseline
FROM recent JOIN issues i ON i.id = recent.issue_id {RULE_FOR_ISSUE}
CROSS JOIN LATERAL (
    SELECT max(median) AS baseline
    FROM (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY COALESCE(c.count, 0))::numeric AS median
          FROM generate_series(0, 1) AS hours_back CROSS JOIN generate_series(1, 7) AS days_back
          LEFT JOIN issue_hourly_counts c
            ON c.issue_id = i.id
           AND c.hour = date_trunc('hour', COALESCE(%(now)s::timestamptz, now()), 'UTC')
                        - (hours_back + 24 * days_back) * interval '1 hour'
          GROUP BY hours_back) medians) usual
WHERE i.status = 'unresolved'
  AND recent.events >= rule.spike_min_count
  AND recent.events >= rule.spike_multiplier * usual.baseline
ORDER BY i.id
"""


class Spike(NamedTuple):
    issue_id: int
    rule_id: int
    events: int  # in the last 60 minutes
    baseline: Decimal


def find_spikes(now: datetime | None = None) -> list[Spike]:
    """The issues that spike by their own app's thresholds. `now` is the database's clock."""
    with role_cursor(SPIKE_CHECK.role, timeout_ms=STATEMENT_TIMEOUT_MS) as cursor:
        cursor.execute(SPIKES, {"kind": "spike", "now": now})
        return [Spike(*row) for row in cursor.fetchall()]
