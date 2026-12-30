"""The tests' guard on their Redis. No Django imports: the harness runs it before Django starts."""

from urllib.parse import urlsplit

import pytest

LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def check_redis(url: str | None, *, variable: str = "RECEIVER_REDIS_URL", database: str = "15") -> None:
    """Stops the run, never skips, if this Redis isn't a reachable local database of that number.

    The tests flush that database, so a shared or remote Redis is refused before anything runs.
    The message never shows the URL, which can hold a password.
    """
    import redis

    parts = urlsplit(url or "")
    if parts.hostname not in LOOPBACK or parts.path.strip("/") != database:
        pytest.exit(f"{variable} must name a local Redis, database {database}, because the tests flush it",
                    returncode=3)
    try:
        redis.Redis.from_url(url, socket_connect_timeout=2, socket_timeout=2).ping()
    except (redis.RedisError, ValueError):
        pytest.exit(f"Redis isn't reachable at {variable}. Start it with: docker compose up -d redis",
                    returncode=3)
