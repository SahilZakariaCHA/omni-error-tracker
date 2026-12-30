"""Migration alerts/0004: the three default rules, and one rule per scope (step 6, D4). Fake data only.

In scratch databases, because these tests migrate, and the migration's rows are gone after a test that commits.
"""

from decimal import Decimal

import psycopg

from tests.test_migrations_and_data import (
    migrate_ok,
    owner_connection,
    scratch_database,  # noqa: F401  (a fixture)
)

BEFORE = ("alerts", "0003")
COLUMNS = "kind, app_id, environment, enabled, spike_multiplier, spike_min_count, cooldown_hours, updated_by"
NEW_ISSUE = ("new_issue", None, "production", True, None, None, 24, "system")
REGRESSION = ("regression", None, "production", True, None, None, 24, "system")
SPIKE = ("spike", None, "production", True, Decimal("5.00"), 20, 6, "system")
INDEXES = {"alert_rules_one_for_all_apps", "alert_rules_one_per_app"}


def rules(conn: psycopg.Connection) -> list[tuple]:
    return conn.execute(f"SELECT {COLUMNS} FROM alert_rules ORDER BY kind, environment").fetchall()


def unique_indexes(conn: psycopg.Connection) -> set[str]:
    return {name for (name,) in conn.execute(
        "SELECT indexname FROM pg_indexes WHERE tablename = 'alert_rules' AND indexname LIKE '%one%'")}


def test_it_adds_exactly_the_three_default_rules(scratch_database: str) -> None:  # noqa: F811
    migrate_ok(database=scratch_database)
    with owner_connection(scratch_database) as conn:
        assert rules(conn) == [NEW_ISSUE, REGRESSION, SPIKE]
        assert unique_indexes(conn) == INDEXES


def test_a_rule_that_is_already_there_is_neither_doubled_nor_changed(scratch_database: str) -> None:  # noqa: F811
    migrate_ok(*BEFORE, database=scratch_database)
    with owner_connection(scratch_database) as conn:
        conn.execute("""INSERT INTO alert_rules (kind, enabled, spike_multiplier, spike_min_count, cooldown_hours,
                        updated_by) VALUES ('spike', false, 9, 90, 48, 'subject-1')""")
        # The same kind for another environment is another scope, so the default is still added.
        conn.execute("INSERT INTO alert_rules (kind, environment, updated_by) "
                     "VALUES ('new_issue', 'staging', 'subject-1')")
        before = rules(conn)
        migrate_ok(database=scratch_database)
        assert rules(conn) == [NEW_ISSUE, before[0], REGRESSION, before[1]]


def test_forward_back_and_forward_keeps_the_rules_and_what_staff_changed(scratch_database: str) -> None:  # noqa: F811
    """Going back must not delete a rule: an alert may refer to it, and staff may have changed it."""
    migrate_ok(database=scratch_database)
    with owner_connection(scratch_database) as conn:
        conn.execute("""INSERT INTO alert_log (rule_id, kind, window_start)
                        SELECT id, kind, now() FROM alert_rules WHERE kind = 'new_issue'""")
        conn.execute("UPDATE alert_rules SET enabled = false, cooldown_hours = 72, updated_by = 'subject-1' "
                     "WHERE kind = 'regression'")
        everything = "SELECT * FROM alert_rules ORDER BY id"
        before = conn.execute(everything).fetchall()
        migrate_ok(*BEFORE, database=scratch_database)
        assert conn.execute(everything).fetchall() == before
        assert unique_indexes(conn) == set()
        migrate_ok(database=scratch_database)
        assert conn.execute(everything).fetchall() == before
        assert unique_indexes(conn) == INDEXES
        assert conn.execute("SELECT count(*) FROM alert_log l JOIN alert_rules r ON r.id = l.rule_id").fetchone() == (1,)
