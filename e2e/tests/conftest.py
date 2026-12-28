"""One Compose stack for the whole run. Tests that ask for `stack` start it; the others don't.

After every test that uses the stack, and once more before it is removed, the logs of
the receiver and the sample apps, and the sample app's counters, are checked (log_checks.py).
"""

from collections.abc import Iterator

import pytest
from stack import Stack


def check_logs(stack: Stack) -> None:
    found = stack.log_problems()
    if found:
        pytest.fail("a log or sample-app's counters show a fault:\n" + "\n".join(found), pytrace=False)


def check_logs_once_quiet(stack: Stack) -> None:
    """The last check: nothing after it would see a report or a retry that arrives late."""
    stack.wait_until_quiet()
    check_logs(stack)


@pytest.fixture(scope="session")
def stack() -> Iterator[Stack]:
    running = Stack.create()
    try:
        running.start()
        yield running
        check_logs_once_quiet(running)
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
