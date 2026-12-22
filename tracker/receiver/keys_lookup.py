"""Finding the key a report was sent with, with a short per-process cache of keys found.

Only keys that were found are cached, under their HMAC, never under the key itself. A revoked
key keeps working in a process that has it cached for at most the cache time (a team question).
"""

import hmac
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from errors.keys import hash_key


@dataclass(frozen=True)
class KeyInfo:
    key_id: int
    app_id: int
    app: str
    environment: str
    key_hash: str


class KeyCache:
    def __init__(self, ttl_seconds: float, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._ttl = ttl_seconds
        self._clock = clock
        self._entries: dict[str, tuple[float, KeyInfo]] = {}
        self._lock = threading.Lock()

    def get(self, key_hash: str) -> KeyInfo | None:
        with self._lock:
            entry = self._entries.get(key_hash)
            if entry is None:
                return None
            expires, info = entry
            if self._clock() >= expires:
                del self._entries[key_hash]
                return None
        # The tracker README asks for a constant-time check whenever hashes are compared in Python.
        return info if hmac.compare_digest(info.key_hash, key_hash) else None

    def put(self, info: KeyInfo) -> None:
        if self._ttl <= 0:
            return
        with self._lock:
            self._entries[info.key_hash] = (self._clock() + self._ttl, info)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


def find(key: str, cache: KeyCache, *, secret: str) -> KeyInfo | None:
    """The key's details, or None if it is unknown, revoked or its app inactive.

    Raises store.Unavailable when the database can't answer, so the caller never mistakes
    an outage for an unknown key.
    """
    from receiver import store

    key_hash = hash_key(key, secret)
    cached = cache.get(key_hash)
    if cached is not None:
        return cached
    info = store.find_key(key_hash)
    if info is not None:
        cache.put(info)
    return info
