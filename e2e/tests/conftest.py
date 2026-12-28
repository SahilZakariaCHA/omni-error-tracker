"""One Compose stack for the whole run. Tests that ask for `stack` start it; the others don't.

After every test that uses the stack, and once more before it is removed, the logs of the receiver
and the sample apps, and the sample app's counters, are checked (log_checks.py). Before it is
removed, everything it holds is also scanned for fake PHI.
"""

from collections.abc import Iterator

import pytest
from places import findings, read_then_stop_samples, scan_then_recreate_samples
from scan import Finding
from stack import Stack


def check_logs(stack: Stack) -> None:
    found = stack.log_problems()
    if found:
        pytest.fail("a log or sample-app's counters show a fault:\n" + "\n".join(found), pytrace=False)


def check_logs_once_quiet(stack: Stack) -> None:
    """The last check: nothing after it would see a report or a retry that arrives late."""
    stack.wait_until_quiet()
    check_logs(stack)


def findings_now(stack: Stack) -> list[Finding]:
    return findings(stack, read_then_stop_samples(stack))


def check_nothing_leaked(stack: Stack) -> None:
    """The clean scan again (test_clean_scan.py), over what every other test sent and caused."""
    if found := findings_now(stack):
        pytest.fail("the last scan found what must not appear:\n"
                    + "\n".join(f"{each.place}: {each.label}" for each in found), pytrace=False)


@pytest.fixture(scope="session")
def stack() -> Iterator[Stack]:
    running = Stack.create()
    try:
        running.start()
        yield running
        try:
            check_logs_once_quiet(running)
        finally:
            check_nothing_leaked(running)  # even then: a leak leaves no trace once the containers are gone
    finally:
        running.finish()


@pytest.fixture
def new_samples(stack: Stack) -> Iterator[None]:
    """New containers before the test, because an earlier warning would hide this one for 300 seconds,
    and after it, so that its warnings are in no later test's log. The old logs are checked first."""
    scan_then_recreate_samples(stack, {})
    yield
    check_logs(stack)
    scan_then_recreate_samples(stack, {})


@pytest.fixture(autouse=True)
def logs_checked_after_every_test(request: pytest.FixtureRequest) -> Iterator[None]:
    if "stack" not in request.fixturenames:
        yield
        return
    running = request.getfixturevalue("stack")
    yield
    check_logs(running)
