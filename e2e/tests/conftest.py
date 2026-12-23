"""One Compose stack for the whole run. Tests that ask for `stack` start it; the scan's own tests don't."""

from collections.abc import Iterator

import pytest
from stack import Stack


@pytest.fixture(scope="session")
def stack() -> Iterator[Stack]:
    running = Stack.create()
    try:
        running.start()
        yield running
    finally:
        running.finish()
