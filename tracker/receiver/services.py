"""The receiver's long-lived parts, built once per process from settings. Tests call reset()."""

from functools import cache

from django.conf import settings

from receiver.contract import Contract, load
from receiver.keys_lookup import KeyCache
from receiver.ratelimit import RateLimiter, redis_client


@cache
def get_contract() -> Contract:
    return load(settings.CONTRACT_V1_DIR)


@cache
def get_limiter() -> RateLimiter:
    bounds = get_contract().protocol["retry_after_seconds"]
    return RateLimiter(redis_client(settings.RECEIVER_REDIS_URL), rate=settings.RECEIVER_RATE_PER_SECOND,
                       burst=settings.RECEIVER_RATE_BURST, fail_open=settings.RECEIVER_RATE_LIMIT_FAIL_OPEN,
                       retry_after=(bounds["min"], bounds["max"]))


@cache
def get_key_cache() -> KeyCache:
    return KeyCache(settings.RECEIVER_KEY_CACHE_SECONDS)


def reset() -> None:
    get_contract.cache_clear()
    get_limiter.cache_clear()
    get_key_cache.cache_clear()
