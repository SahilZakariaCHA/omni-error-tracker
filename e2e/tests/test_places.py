"""The readers behind the clean scan refuse to read too little. No Docker: each is given its parts."""

from collections.abc import Callable
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from places import read_redis, require_all_containers
from stack import StackError

LOGS = {("receiver", "a1"): "line", ("migrate", "b2"): "line", ("keys", "c3"): ""}


def check(logs: dict, ids: set[str] = frozenset({"a1", "b2", "c3"}),
          services: set[str] = frozenset({"receiver", "migrate", "keys"})) -> None:
    require_all_containers(logs, ids=set(ids), services=set(services))


def test_every_container_read_passes() -> None:
    check(LOGS)


def test_a_second_one_off_container_of_a_service_must_be_read_too() -> None:
    with pytest.raises(StackError, match="not read"):
        check(LOGS, ids={"a1", "b2", "c3", "d4"})


def test_a_service_without_a_container_fails() -> None:
    with pytest.raises(StackError, match="certificates"):
        check(LOGS, services={"receiver", "migrate", "keys", "certificates"})


def test_an_empty_log_fails_unless_the_service_never_prints() -> None:
    with pytest.raises(StackError, match="receiver"):
        check({**LOGS, ("receiver", "a1"): "\n"})


class Store:
    """A few Redis commands over a dict. `on_read` runs before each value is read."""

    def __init__(self, held: dict[bytes, object], on_read: Callable[[dict], None] = lambda held: None) -> None:
        self.held, self.on_read = held, on_read

    def info(self, _: str) -> dict:
        return {"db0": {}} if self.held else {}

    def dbsize(self) -> int:
        return len(self.held)

    def scan_iter(self) -> list[bytes]:
        return list(self.held)

    def type(self, key: bytes) -> bytes:
        self.on_read(self.held)
        kinds = {dict: b"hash", bytes: b"string", type(None): b"none"}
        return kinds.get(type(self.held.get(key)), b"stream")

    def get(self, key: bytes) -> bytes:
        return self.held[key]

    def hgetall(self, key: bytes) -> dict:
        return self.held[key]


def read(store: Store) -> dict[str, str]:
    return read_redis(SimpleNamespace(redis=lambda **_: nullcontext(store)))


def test_redis_keys_fields_and_values_are_all_read() -> None:
    assert read(Store({b"bucket": {b"tokens": b"199"}, b"name": b"text \xff"})) == {
        "bucket": "tokens\n199", "name": "text \\xff"}


def test_a_redis_without_keys_fails() -> None:
    with pytest.raises(StackError, match="no keys"):
        read(Store({}))


def test_a_key_that_expires_while_reading_starts_the_read_again() -> None:
    assert read(Store({b"old": b"1", b"new": b"2"}, lambda held: held.pop(b"old", None))) == {"new": "2"}


def test_a_value_of_a_type_the_scan_cant_read_fails() -> None:
    with pytest.raises(StackError, match="stream"):
        read(Store({b"events": ["entry"]}))
