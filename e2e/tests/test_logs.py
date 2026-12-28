"""Every container's log can be read, and Postgres's own holds no stored values (step 5, phase 2b)."""

import psycopg
import pytest
from psycopg import sql
from scan import Value, find, secret
from stack import SETUP_STEPS, Stack, good_report

# Made up, and not a fixture's value: finding it can only mean this test's insert was logged.
PLANTED = "000-98-1234"


def test_one_off_containers_logs_are_read_too(stack: Stack) -> None:
    logs = stack.container_logs()

    assert {*SETUP_STEPS, "certificates", "receiver", "postgres", "redis", "broker", "sample-web",
            "sample-worker"} == logs.keys()
    assert "Applying errors.0001" in logs["migrate"]


def test_the_key_containers_log_holds_no_key(stack: Stack) -> None:
    keys = [secret(f"{name} key", key) for name, key in stack.keys.items()]

    assert find(keys, {"keys": stack.container_logs()["keys"]}) == []


def test_postgres_logs_an_error_without_the_values_in_it(stack: Stack) -> None:
    # A literal, not a parameter: Postgres would log the whole statement by default.
    insert = sql.SQL("INSERT INTO apps (name, display_name) VALUES ('Not Valid', {})").format(sql.Literal(PLANTED))
    with stack.admin() as admin, pytest.raises(psycopg.errors.CheckViolation) as refused:
        admin.execute(insert)
    # The row is in the DETAIL that Postgres made, so there was something to keep out of the log.
    assert PLANTED in refused.value.diag.message_detail

    log = stack.log("postgres")
    assert 'violates check constraint "apps_name_format"' in log
    assert find([Value("planted value", PLANTED)], {"postgres": log}) == []


def test_the_check_after_every_test_sees_the_running_receiver(stack: Stack) -> None:
    """Its rules are tested on sample lines (test_log_checks.py). This proves it reads the real log."""
    assert stack.log_problems() == []

    assert stack.post(good_report(), key=None).status == 401  # not declared as expected
    [found] = stack.log_problems()
    stack.expected_401s += 1  # declared now, so the check after this test passes

    assert "401" in found
