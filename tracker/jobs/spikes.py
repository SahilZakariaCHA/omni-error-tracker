"""The spike check: which issues have far more events than usual at this time of day (section 5 of the step 6 plan).

A new or returned issue has quiet days behind it that say nothing about its usual rate, so it is compared only
with hours since it began. An hour missed in an outage would look quiet too, so the check runs the rollup first.
"""

from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal
from typing import NamedTuple

from config.database import role_cursor
from jobs.alerts import rule_for_issue
from jobs.rollup import roll_up
from jobs.runner import CountsNotReady, with_lock_of
from jobs.schedule import ROLLUP, SPIKE_CHECK

STATEMENT_TIMEOUT_MS = 30_000
ROLLUP_WAIT_MS = 60_000  # the rollup starts at the same moment, every 10 minutes

# The last 60 minutes usually span two clock hours. Each has its own median over the 7 days before, and the
# higher is the baseline, so a busy hour that begins or ends is not a spike. Days are 24 hours: '1 day' follows
# the session's time zone, and can be 23 or 25. The median of whole numbers is exact as numeric; as the float it
# comes as, a multiple of it can miss its own boundary.
#
# An issue starts when it is first seen or comes back, whichever is later (GREATEST skips an empty regressed_at).
# Only hours that began at or after the start are compared; one with no stored count was quiet. The issue is
# skipped until both clock hours have a full past day, or a busy hour could be judged by its quiet neighbour alone.
# The earlier one began up to 2 hours ago, so that is 25 to 26 hours after the start.
SPIKES = f"""
WITH recent AS (
    SELECT issue_id, count(*) AS events FROM events
    WHERE received_at > COALESCE(%(now)s::timestamptz, now()) - interval '1 hour'
      AND received_at <= COALESCE(%(now)s::timestamptz, now())
    GROUP BY issue_id)
SELECT i.id AS issue_id, rule.id AS rule_id, recent.events, usual.baseline, rule.cooldown_hours
FROM recent JOIN issues i ON i.id = recent.issue_id {rule_for_issue("spike")}
CROSS JOIN LATERAL (SELECT GREATEST(i.first_seen, i.regressed_at) AS start) began
CROSS JOIN LATERAL (
    SELECT max(median) AS baseline
    FROM (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY COALESCE(c.count, 0))::numeric AS median
          FROM generate_series(0, 1) AS hours_back CROSS JOIN generate_series(1, 7) AS days_back
          CROSS JOIN LATERAL (SELECT date_trunc('hour', COALESCE(%(now)s::timestamptz, now()), 'UTC')
                                     - (hours_back + 24 * days_back) * interval '1 hour' AS hour) past
          LEFT JOIN issue_hourly_counts c ON c.issue_id = i.id AND c.hour = past.hour
          WHERE past.hour >= began.start
          GROUP BY hours_back) medians) usual
WHERE i.status = 'unresolved'
  AND began.start <= date_trunc('hour', COALESCE(%(now)s::timestamptz, now()), 'UTC') - interval '25 hours'
  AND recent.events >= rule.spike_min_count
  AND recent.events >= rule.spike_multiplier * usual.baseline
"""

FIND_SPIKES = f"SELECT issue_id, rule_id, events, baseline FROM ({SPIKES}) spike ORDER BY issue_id"

# A spike inside its cooldown isn't stored, or a long one would add a row every hour (D6). The cooldown is the
# regression's: from when the last alert that wasn't suppressed was made, and compared as an age.
RECORD_SPIKES = f"""
INSERT INTO alert_log (issue_id, rule_id, kind, window_start, status)
SELECT spike.issue_id, spike.rule_id, 'spike', date_trunc('hour', COALESCE(%(now)s::timestamptz, now()), 'UTC'), 'pending'
FROM ({SPIKES}) spike
WHERE NOT EXISTS (SELECT 1 FROM alert_log a
                  WHERE a.issue_id = spike.issue_id AND a.kind = 'spike' AND a.status <> 'suppressed'
                    AND COALESCE(%(now)s::timestamptz, now()) - a.created_at < spike.cooldown_hours * interval '1 hour')
ON CONFLICT (issue_id, kind, window_start) DO NOTHING
"""


class Spike(NamedTuple):
    issue_id: int
    rule_id: int
    events: int  # in the last 60 minutes
    baseline: Decimal


def check_spikes(now: datetime | None = None, *, wait_ms: int = ROLLUP_WAIT_MS) -> Mapping[str, int]:
    """Completes the hourly counts, then records the spikes. If the rollup fails or can't be run, records none."""
    if not with_lock_of(ROLLUP, lambda: roll_up(now), wait_ms=wait_ms):
        raise CountsNotReady
    return record_spikes(now)


def find_spikes(now: datetime | None = None) -> list[Spike]:
    """The issues that spike by their own app's thresholds, in a cooldown or not. `now` is the database's clock."""
    with role_cursor(SPIKE_CHECK.role, timeout_ms=STATEMENT_TIMEOUT_MS) as cursor:
        cursor.execute(FIND_SPIKES, {"now": now})
        return [Spike(*row) for row in cursor.fetchall()]


def record_spikes(now: datetime | None = None) -> Mapping[str, int]:
    """Records an alert for each spike that isn't in its cooldown. Only right on complete counts: see check_spikes."""
    with role_cursor(SPIKE_CHECK.role, timeout_ms=STATEMENT_TIMEOUT_MS) as cursor:
        cursor.execute(RECORD_SPIKES, {"now": now})
        return {"spikes": cursor.rowcount}
