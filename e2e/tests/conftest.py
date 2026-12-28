"""One Compose stack for the whole run. Tests that ask for `stack` start it; the others don't.

After every test that uses the stack, and once more before it is removed, the logs of
the receiver and the sample apps, and the sample app's counters, are checked (log_checks.py). Before it is removed, everything it holds is also scanned for fake PHI.
"""

from collections.abc import Iterator

import pytest
from places import findings, read_everything
from scan import Finding
from stack import DIRECT_APP, Stack, good_report


def check_logs(stack: Stack) -> None:
    found = stack.log_problems()
    if found:
        pytest.fail("a log or sample-app's counters show a fault:\n" + "\n".join(found), pytrace=False)


def check_logs_once_quiet(stack: Stack) -> None:
    """The last check: nothing after it would see a report or a retry that arrives late."""
    stack.wait_until_quiet()
    check_logs(stack)


def findings_now(stack: Stack) -> list[Finding]:
    """A Redis bucket expires 11 seconds after its last use, so a report is sent just before."""
    if stack.post(good_report(), key=stack.keys[DIRECT_APP]).status != 202:
        pytest.fail("the report sent before the last scan was refused", pytrace=False)
    return findings(stack, read_everything(stack))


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
        check_logs_once_quiet(running)
        check_nothing_leaked(running)
    finally:
        running.finish()


@pytest.fixture(autouse=True)
def logs_checked_after_every_test(request: pytest.FixtureRequest) -> Iterator[None]:
    if "stack" not in request.fixturenames:
        yield
        return
    running = request.getfixturevalue("stack")
    yield
    check_logs(running)
