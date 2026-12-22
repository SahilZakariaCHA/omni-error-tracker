"""The per-key rate limit, against the local Redis (phase 2 of step 4)."""

import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import redis
from django.conf import settings

from receiver.ratelimit import BREAKER_SECONDS, RateLimiter, redis_client
from tests.redis_check import check_redis

TRACKER = Path(__file__).resolve().parents[1]
REPO = TRACKER.parent
RETRY = (1, 60)  # protocol.json retry_after_seconds, checked below
UNREACHABLE = "redis://127.0.0.1:1/15"


@pytest.fixture
def client() -> redis.Redis:
    client = redis_client(settings.RECEIVER_REDIS_URL)
    client.flushdb()
    yield client
    client.flushdb()


def limiter(client: redis.Redis, *, rate: float = 20, burst: int = 200, fail_open: bool = True,
            clock=time.monotonic) -> RateLimiter:
    return RateLimiter(client, rate=rate, burst=burst, fail_open=fail_open, retry_after=RETRY, clock=clock)


def test_retry_after_bounds_match_the_protocol() -> None:
    from receiver import contract

    protocol = contract.load(settings.CONTRACT_V1_DIR).protocol
    assert (protocol["retry_after_seconds"]["min"], protocol["retry_after_seconds"]["max"]) == RETRY


def test_the_burst_is_allowed_and_the_next_is_refused(client: redis.Redis) -> None:
    bucket = limiter(client, rate=0.001, burst=5)
    assert [bucket.take(1).allowed for _ in range(5)] == [True] * 5
    refused = bucket.take(1)
    assert not refused.allowed
    assert refused.retry_after == 60


def test_the_bucket_refills(client: redis.Redis) -> None:
    # A token takes 200 ms to come back: far longer than two round trips to the local Redis.
    bucket = limiter(client, rate=5, burst=1)
    assert bucket.take(1).allowed
    assert not bucket.take(1).allowed
    time.sleep(0.3)
    assert bucket.take(1).allowed


@pytest.mark.parametrize(("rate", "expected"), [(10, 1), (1, 1), (0.5, 2), (0.001, 60)])
def test_retry_after_is_whole_seconds_within_the_bounds(client: redis.Redis, rate: float, expected: int) -> None:
    bucket = limiter(client, rate=rate, burst=1)
    bucket.take(1)
    refused = bucket.take(1)
    assert not refused.allowed
    assert isinstance(refused.retry_after, int)
    assert refused.retry_after == expected


def test_keys_have_their_own_buckets(client: redis.Redis) -> None:
    bucket = limiter(client, rate=0.001, burst=1)
    assert bucket.take(1).allowed
    assert not bucket.take(1).allowed
    assert bucket.take(2).allowed


def test_an_allowed_take_has_no_retry_after(client: redis.Redis) -> None:
    assert limiter(client).take(1).retry_after is None


def test_buckets_expire_once_full_again(client: redis.Redis) -> None:
    limiter(client, rate=10, burst=5).take(7)
    ttl_ms = client.pttl(next(iter(client.scan_iter())))
    assert 0 < ttl_ms <= 1500


def test_concurrent_takes_never_exceed_the_burst(client: redis.Redis) -> None:
    bucket = limiter(client, rate=0.001, burst=50)
    barrier = threading.Barrier(20)
    allowed: list[bool] = []
    lock = threading.Lock()

    def take_ten() -> None:
        barrier.wait(timeout=10)
        results = [bucket.take(9).allowed for _ in range(10)]
        with lock:
            allowed.extend(results)

    threads = [threading.Thread(target=take_ten) for _ in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert len(allowed) == 200
    assert sum(allowed) == 50


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_redis_down_fails_open_with_one_warning_a_minute(caplog: pytest.LogCaptureFixture) -> None:
    clock = FakeClock()
    bucket = limiter(redis_client(UNREACHABLE), fail_open=True, clock=clock)
    with caplog.at_level(logging.DEBUG):
        assert all(bucket.take(1).allowed for _ in range(3))
        clock.now += 59
        assert bucket.take(1).allowed
        # Redis was just tried again and failed, so the next try comes after a pause.
        clock.now += BREAKER_SECONDS + 1
        assert bucket.take(1).allowed
    warnings = [record for record in caplog.records if record.levelno >= logging.WARNING]
    assert len(warnings) == 2
    assert {record.getMessage() for record in warnings} == {
        "rate limit store unavailable (ConnectionError); letting reports through"}


def test_redis_down_fails_closed_when_set_to(caplog: pytest.LogCaptureFixture) -> None:
    bucket = limiter(redis_client(UNREACHABLE), fail_open=False)
    with caplog.at_level(logging.DEBUG):
        refused = bucket.take(1)
    assert not refused.allowed
    assert refused.retry_after == 60
    assert [record.getMessage() for record in caplog.records] == [
        "rate limit store unavailable (ConnectionError); refusing reports"]


class FlakyScript:
    """Stands in for the registered Lua script: fails while `down`, and counts every call."""

    def __init__(self) -> None:
        self.down = True
        self.calls = 0

    def __call__(self, *, keys: list[str], args: list) -> list:
        self.calls += 1
        if self.down:
            raise redis.TimeoutError
        return [1, "0"]


class FlakyClient:
    def __init__(self) -> None:
        self.script = FlakyScript()

    def register_script(self, _source: str) -> FlakyScript:
        return self.script


@pytest.mark.parametrize("fail_open", [True, False])
def test_after_a_failure_redis_is_left_alone_for_a_while(fail_open: bool) -> None:
    clock = FakeClock()
    store = FlakyClient()
    bucket = limiter(store, fail_open=fail_open, clock=clock)
    first = [bucket.take(1) for _ in range(20)]
    assert store.script.calls == 1
    assert {decision.allowed for decision in first} == {fail_open}
    clock.now += BREAKER_SECONDS - 0.1
    bucket.take(1)
    assert store.script.calls == 1
    clock.now += 0.2
    store.script.down = False
    assert bucket.take(1).allowed
    assert bucket.take(1).allowed
    assert store.script.calls == 3


def test_a_failure_after_the_pause_starts_a_new_pause() -> None:
    clock = FakeClock()
    store = FlakyClient()
    bucket = limiter(store, clock=clock)
    bucket.take(1)
    clock.now += BREAKER_SECONDS
    bucket.take(1)
    bucket.take(1)
    assert store.script.calls == 2


def test_a_hanging_redis_gives_up_quickly() -> None:
    # A listening socket that never answers stands in for a stalled Redis.
    import socket

    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()
    try:
        bucket = limiter(redis_client(f"redis://127.0.0.1:{server.getsockname()[1]}/0"))
        started = time.monotonic()
        assert bucket.take(1).allowed
        assert time.monotonic() - started < 1
    finally:
        server.close()


def test_the_limiter_logs_no_key_material(client: redis.Redis, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG):
        limiter(client, rate=0.001, burst=1).take(424242)
        limiter(client, rate=0.001, burst=1).take(424242)
        limiter(redis_client(UNREACHABLE)).take(424242)
    assert all("424242" not in record.getMessage() for record in caplog.records)


@pytest.mark.parametrize(
    ("rate", "burst"), [(0, 10), (-1, 10), (10, 0), (10, -5)], ids=["zero-rate", "negative-rate",
                                                                    "zero-burst", "negative-burst"])
def test_nonsense_limits_are_refused(rate: float, burst: int) -> None:
    with pytest.raises(ValueError):
        RateLimiter(redis_client(UNREACHABLE), rate=rate, burst=burst, fail_open=True, retry_after=RETRY)


@pytest.mark.parametrize("url", ["redis://cache.internal.example.com:6379/15", "redis://198.51.100.5:6379/15",
                                 "redis://127.0.0.1:56379/0", "redis://127.0.0.1:56379", "rediss://localhost/14"])
def test_the_tests_refuse_a_redis_they_could_wipe(url: str) -> None:
    """The tests flush their Redis, so it must be a local one, on database 15."""
    with pytest.raises(pytest.exit.Exception) as stopped:
        check_redis(url)
    assert "local Redis, database 15" in str(stopped.value)
    assert "cache.internal" not in str(stopped.value)
    assert "198.51.100.5" not in str(stopped.value)


@pytest.mark.parametrize("url", ["redis://127.0.0.1:56379/15", "redis://localhost:56379/15"])
def test_a_local_redis_on_database_15_is_used(url: str) -> None:
    check_redis(url)


def test_unreachable_redis_stops_the_run_with_a_clear_message() -> None:
    env = {**os.environ, "RECEIVER_REDIS_URL": UNREACHABLE}
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-c", str(TRACKER / "pytest.ini"),
         str(TRACKER / "tests" / "test_harness.py::test_settings_load"), "-p", "no:cacheprovider",
         "--no-cov"],
        check=False, env=env, cwd=REPO, capture_output=True, text=True, timeout=120,
    )
    output = run.stdout + run.stderr
    assert run.returncode != 0
    assert "Redis isn't reachable" in output
    assert "docker compose up -d redis" in output
    assert "passed" not in output
