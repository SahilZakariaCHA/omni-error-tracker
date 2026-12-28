"""Every container's log can be read, a crash in a sample app is noticed, and Postgres's own holds no stored
values (step 5, phase 2b)."""

import time

import psycopg
import pytest
from psycopg import sql
from scan import Value, find, secret
from stack import SETUP_STEPS, Stack, good_report

# Made up, and not a fixture's value: finding it can only mean this test's insert was logged.
PLANTED = "000-98-1234"
# Kills one child of the container's first process, as running out of memory would, and prints its pid.
KILL_A_WORKER = """
import os, signal
children = [int(pid) for pid in os.listdir("/proc")
            if pid.isdigit() and open(f"/proc/{pid}/stat").read().rpartition(")")[2].split()[1] == "1"]
os.kill(min(children), signal.SIGKILL)
print(min(children))
"""
NOTICED_SECONDS = 15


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


@pytest.mark.parametrize(("service", "line"), [
    ("sample-web", "[ERROR] Worker (pid:{pid}) was sent SIGKILL! Perhaps out of memory?"),
    ("sample-worker", "Process 'ForkPoolWorker-{number}' pid:{pid} exited with 'signal 9 (SIGKILL)'"),
])
def test_a_crashed_worker_in_a_sample_app_fails_unless_declared(stack: Stack, service: str, line: str) -> None:
    assert stack.log_problems() == []

    pid = stack.execute(service, "python", "-c", KILL_A_WORKER).strip()
    deadline = time.monotonic() + NOTICED_SECONDS
    while not (found := stack.log_problems()) and time.monotonic() < deadline:
        time.sleep(0.2)

    assert len(found) == 1 and service in found[0]
    [seen] = [each for each in stack.log(service).splitlines() if f"pid:{pid}" in each and "SIGKILL" in each]
    exact = line.format(pid=pid, number=seen.partition("ForkPoolWorker-")[2].partition("'")[0])
    stack.expect_line(service, exact)  # declared now, so the check after this test passes
    assert stack.log_problems() == []
