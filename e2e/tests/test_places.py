"""The readers behind the clean scan refuse to read too little. No Docker: each is given its parts."""

import subprocess
import sys
from collections import Counter
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import places
import pytest
from places import (
    LIST_FILES,
    Everything,
    read_files,
    read_redis,
    read_slow_log,
    require_all_containers,
    without_lines,
)
from scan import Finding, fake_phi, find
from stack import StackError

import conftest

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


HOME_LINE = '  File "/home/jane.testpatient/app/records/plants.py", line 9, in log'
SKIP = Counter(["Traceback (most recent call last):", HOME_LINE])
PLANTED_LOG = "\n".join(["INFO normal -", *SKIP, "ERROR normal -"])


def test_only_the_exact_lines_are_skipped_and_only_once_each() -> None:
    assert without_lines(PLANTED_LOG, SKIP) == "INFO normal -\nERROR normal -"
    assert without_lines(f"{PLANTED_LOG}\n{HOME_LINE}", SKIP).endswith(HOME_LINE)
    assert SKIP.total() == 2  # what the caller holds isn't used up


@pytest.mark.parametrize("line", [HOME_LINE + " ", HOME_LINE.strip(), "x" + HOME_LINE,
                                  "opened /home/jane.testpatient/app/records/plants.py"])
def test_the_fake_home_folder_on_any_other_line_is_still_found(line: str) -> None:
    left = without_lines(f"{line}\n{PLANTED_LOG}\n{line}", SKIP)

    assert left.count("jane.testpatient") == 2
    assert find(fake_phi(), {"log": left})


def test_a_line_to_skip_that_isnt_there_is_an_error() -> None:
    with pytest.raises(StackError, match="skip"):
        without_lines("INFO normal -", SKIP)


def test_the_sample_containers_are_recreated_only_after_a_clean_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stopped first, so that nothing can be logged after the scan and lost."""
    done: list[str] = []
    stack = SimpleNamespace(stop_samples=lambda: done.append("stop"), recreate_samples=lambda: done.append("recreate"))
    everything = Everything(tables={}, rows={}, containers={"sample-web 1": "old"}, redis={}, slow_log="", files={})
    monkeypatch.setattr(places, "read_after_a_report", lambda _: done.append("read") or everything)
    monkeypatch.setattr(places, "read_containers", lambda _: done.append("logs") or {"sample-web 1": PLANTED_LOG})
    scanned = []
    monkeypatch.setattr(places, "findings", lambda _, seen: done.append("scan") or scanned.append(seen) or [])

    places.scan_then_recreate_samples(stack, {"sample-web": SKIP})

    assert done == ["read", "stop", "logs", "scan", "recreate"]
    assert scanned[0].containers == {"sample-web 1": "INFO normal -\nERROR normal -"}

    done.clear()
    monkeypatch.setattr(places, "findings", lambda *_: [Finding("container sample-web 1", "a label")])
    with pytest.raises(StackError, match="a label"):
        places.scan_then_recreate_samples(stack, {"sample-web": SKIP})
    assert "recreate" not in done


def test_every_place_read_is_scanned() -> None:
    """Exited and one-off containers included: the planted values are only in running ones."""
    parts = {"containers": {"migrate 1": "log one", "receiver 2": "log two"}, "redis": {"key": "value"},
             "files": {"receiver file #1": "path"}}
    everything = Everything(tables={"public.apps": {"name": "a name"}}, rows={}, slow_log="slow", **parts)

    text = everything.places().values()

    assert sorted(text) == sorted(["log one", "log two", "key\nvalue", "path", "a name", "slow"])


def test_a_sorted_sets_scores_are_read() -> None:
    store = SimpleNamespace(type=lambda _: b"zset", zrange=lambda *_, withscores=False: [(b"member", 123.0)])

    assert places._value(store, b"key") == "member\n123.0"


def test_a_column_left_out_is_an_error_not_a_pass() -> None:
    listed = {("public", "events", "route"), ("public", "events", "frames")}
    places.require_all_columns(listed, listed)

    with pytest.raises(StackError, match="public.events.route"):
        places.require_all_columns(listed - {("public", "events", "route")}, listed)


def test_the_last_scan_reads_what_the_sample_apps_log_as_they_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    everything = Everything(tables={}, rows={}, containers={"sample-web 1": "before"}, redis={}, slow_log="", files={})
    log = {"sample-web 1": "before"}
    monkeypatch.setattr(places, "read_after_a_report", lambda _: everything)
    monkeypatch.setattr(places, "read_containers", lambda _: dict(log))
    monkeypatch.setattr(conftest, "findings", lambda _, seen: seen.containers["sample-web 1"])
    stack = SimpleNamespace(stop_samples=lambda: log.update({"sample-web 1": "before, then stopping"}))

    assert conftest.findings_now(stack) == "before, then stopping"
