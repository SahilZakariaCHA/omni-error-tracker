"""The alert check: which issues deserve an alert, recorded for step 7 to send (D4 to D6)."""

# Joins an issue `i` to the one rule that applies to it, or drops the issue. An app's own rule replaces the
# general one even when it is disabled, so `enabled` is checked only once the rule is chosen (D4).
RULE_FOR_ISSUE = """
JOIN LATERAL (SELECT r.* FROM alert_rules r
              WHERE r.kind = %(kind)s AND r.environment = i.environment
                AND (r.app_id = i.app_id OR r.app_id IS NULL)
              ORDER BY r.app_id NULLS LAST LIMIT 1) rule ON rule.enabled
"""
