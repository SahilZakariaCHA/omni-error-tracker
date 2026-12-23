"""One Compose stack for the whole run. Tests that ask for `stack` start it; the others don't.

After every test that uses the stack, and once more before it is removed, the receiver's log and
the sample app's counters are checked (log_checks.py).
"""

from collections.abc import Iterator

import pytest
from stack import Stack


def check_logs(stack: Stack) -> None:
    found = stack.log_problems()
    if found:
        pytest.fail("the receiver's log or sample-app's counters show a fault:\n" + "\n".join(found), pytrace=False)


@pytest.fixture(scope="session")
def stack() -> Iterator[Stack]:
    running = Stack.create()
    try:
        running.start()
        yield running
        check_logs(running)  # for reports that arrived late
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
