"""The per-key rate limit: a token bucket in Redis, one atomic script per report.

Buckets are named by the key's database id, never by the key or its hash. If Redis fails,
reports are let through (or refused, when set to fail closed) with at most one warning a minute,
and Redis is left alone for a few seconds, so a stalled Redis doesn't slow every report.
Postgres and the 503 path still protect the system when it fails open (system design section 3).
"""

import logging
import math
import time
from collections.abc import Callable
from dataclasses import dataclass

import redis

logger = logging.getLogger("receiver.ratelimit")

BUCKET_PREFIX = "omni-error-tracker:rate:v1:"
# Short, so a stalled Redis can't hold up a report for long.
REDIS_TIMEOUT_SECONDS = 0.1
WARNING_INTERVAL_SECONDS = 60
# After a failure, decide without Redis for this long, then try it again.
BREAKER_SECONDS = 5
# Keep an idle bucket this much longer than it takes to fill up again.
EXPIRY_MARGIN_MS = 1000

# KEYS[1] bucket; ARGV rate (tokens a second), burst, expiry in ms. Redis's own clock is used,
# so every receiver task agrees on the time. Floats are returned as text, since Lua numbers
# become integers on the way back.
TAKE_SCRIPT = """
local rate = tonumber(ARGV[1])
local burst = tonumber(ARGV[2])
local now_parts = redis.call('TIME')
local now = tonumber(now_parts[1]) + tonumber(now_parts[2]) / 1000000
local stored = redis.call('HMGET', KEYS[1], 'tokens', 'at')
local tokens = tonumber(stored[1]) or burst
local at = tonumber(stored[2]) or now
tokens = math.min(burst, tokens + math.max(0, now - at) * rate)
local allowed = 0
local wait = 0
if tokens >= 1 then
  tokens = tokens - 1
  allowed = 1
else
  wait = (1 - tokens) / rate
end
redis.call('HSET', KEYS[1], 'tokens', tostring(tokens), 'at', tostring(now))
redis.call('PEXPIRE', KEYS[1], ARGV[3])
return {allowed, tostring(wait)}
"""


@dataclass(frozen=True)
class Decision:
    allowed: bool
    retry_after: int | None = None


def redis_client(url: str) -> redis.Redis:
    return redis.Redis.from_url(url, socket_timeout=REDIS_TIMEOUT_SECONDS,
                                socket_connect_timeout=REDIS_TIMEOUT_SECONDS)


class RateLimiter:
    def __init__(self, client: redis.Redis, *, rate: float, burst: int, fail_open: bool,
                 retry_after: tuple[int, int], clock: Callable[[], float] = time.monotonic) -> None:
        if rate <= 0 or burst < 1:
            raise ValueError("the rate must be above 0 and the burst at least 1")
        self._client = client
        self._script = client.register_script(TAKE_SCRIPT)
        self._rate = rate
        self._burst = burst
        self._fail_open = fail_open
        self._retry_min, self._retry_max = retry_after
        self._expiry_ms = math.ceil(burst / rate * 1000) + EXPIRY_MARGIN_MS
        self._clock = clock
        self._last_warning: float | None = None
        self._retry_at: float | None = None

    def take(self, key_id: int) -> Decision:
        """Takes one token from the key's bucket."""
        if self._retry_at is not None and self._clock() < self._retry_at:
            return self._without_redis()
        try:
            allowed, wait = self._script(keys=[f"{BUCKET_PREFIX}{key_id}"],
                                         args=[self._rate, self._burst, self._expiry_ms])
        except redis.RedisError as error:
            return self._unavailable(error)
        self._retry_at = None
        if allowed:
            return Decision(True)
        seconds = math.ceil(float(wait))
        return Decision(False, min(self._retry_max, max(self._retry_min, seconds)))

    def _unavailable(self, error: redis.RedisError) -> Decision:
        now = self._clock()
        self._retry_at = now + BREAKER_SECONDS
        if self._last_warning is None or now - self._last_warning >= WARNING_INTERVAL_SECONDS:
            self._last_warning = now
            action = "letting reports through" if self._fail_open else "refusing reports"
            logger.warning("rate limit store unavailable (%s); %s", type(error).__name__, action)
        return self._without_redis()

    def _without_redis(self) -> Decision:
        return Decision(True) if self._fail_open else Decision(False, self._retry_max)
