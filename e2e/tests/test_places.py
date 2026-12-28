"""The readers behind the clean scan refuse to read too little. No Docker: each is given its parts."""

import subprocess
import sys
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
from places import (
    LIST_FILES,
    read_files,
    read_redis,
    read_slow_log,
    require_all_containers,
)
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


def listed(*folders: Path) -> str:
    """What the script that runs inside a container prints, run here on folders of this test's own."""
    done = subprocess.run([sys.executable, "-c", LIST_FILES, *map(str, folders)], capture_output=True, text=True,
                          check=False)
    return done.stdout + done.stderr


def files(answer: str) -> dict[str, str]:
    return read_files(SimpleNamespace(execute=lambda *_: answer), services=("receiver",))


def test_every_files_name_and_content_are_read(tmp_path: Path) -> None:
    (tmp_path / "deep" / "er").mkdir(parents=True)
    (tmp_path / "deep" / "er" / "report.json").write_text("first", encoding="utf-8")
    (tmp_path / ".hidden").write_bytes(b"second \xff")
    (tmp_path / "link").symlink_to("third")

    read = files(listed(tmp_path))

    text = "\n".join(read.values())
    assert all(part in text for part in ("er/report.json", "first", ".hidden", "second \\xff", "link", "third"))
    assert not any("report" in place or "hidden" in place for place in read)  # a file's name could be a leak
    assert all(place.startswith("receiver ") for place in read)


def test_empty_folders_give_no_files(tmp_path: Path) -> None:
    assert files(listed(tmp_path)) == {}


def test_a_folder_that_isnt_there_is_an_error_not_a_pass(tmp_path: Path) -> None:
    with pytest.raises(StackError, match="receiver"):
        files(listed(tmp_path, tmp_path / "missing"))


def test_an_unreadable_file_is_an_error_not_a_pass(tmp_path: Path) -> None:
    (tmp_path / "private").write_text("text", encoding="utf-8")
    (tmp_path / "private").chmod(0)

    with pytest.raises(StackError, match="receiver"):
        files(listed(tmp_path))


def slow_log(entries: list[bytes], most: int = 128) -> str:
    store = SimpleNamespace(
        slowlog_len=lambda: len(entries), config_get=lambda _: {"slowlog-max-len": str(most)},
        slowlog_get=lambda number: [{"command": entry} for entry in entries[:number]])
    return read_slow_log(SimpleNamespace(redis=lambda **_: nullcontext(store)))


def test_every_command_in_redis_slow_log_is_read() -> None:
    commands = [f"SET key-{number}".encode() for number in range(20)]  # more than the 10 Redis gives by default

    assert slow_log(commands).splitlines() == [command.decode() for command in commands]
    assert slow_log([]) == ""


def test_a_full_slow_log_is_an_error_because_older_entries_are_gone() -> None:
    with pytest.raises(StackError, match="slow log"):
        slow_log([b"PING"] * 3, most=3)
