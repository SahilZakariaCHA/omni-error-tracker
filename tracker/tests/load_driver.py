"""A small load driver for the receiver: HTTPS keep-alive senders, paced or flat out. Stdlib only.

Adapted from the step 0 benchmark (docs/decisions/protocol-benchmark/bench.py): one reused
connection per sender, latency per request, and the same percentile method. Reports are fake.
"""

import http.client
import json
import random
import ssl
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Self

ERROR_TYPES = 50
TIMEOUT_SECONDS = 15


def percentile(values: list[float], p: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return float("nan")
    k = (len(ordered) - 1) * p / 100
    low, high = int(k), min(int(k) + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (k - low)


def report(app: str, rng: random.Random, *, event_id: bool = True) -> bytes:
    """A valid v1 report for one of a few error types, each its own issue."""
    kind = rng.randrange(ERROR_TYPES)
    body = {
        "app": app, "environment": "production", "error_type": f"sample_app.errors.LoadError{kind}",
        "task": None, "route": "/invoices/<id>/", "timestamp": "2026-12-21T10:00:00.000Z",
        "frames": [{"file": "sample_app/views.py", "function": f"handler_{kind}", "line": 10, "in_app": True}],
    }
    if event_id:
        body["event_id"] = str(uuid.uuid4())
    return json.dumps(body, separators=(",", ":")).encode()


@dataclass
class Results:
    latencies_ms: list[float] = field(default_factory=list)
    statuses: Counter = field(default_factory=Counter)
    errors: Counter = field(default_factory=Counter)
    seconds: float = 0.0

    def summary(self) -> dict:
        sent = sum(self.statuses.values())
        return {
            "sent": sent, "seconds": round(self.seconds, 2), "per_second": round(sent / self.seconds, 1),
            "statuses": dict(sorted(self.statuses.items())), "client_errors": dict(self.errors),
            "latency_ms": {name: round(percentile(self.latencies_ms, p), 2)
                           for name, p in (("p50", 50), ("p95", 95), ("p99", 99), ("max", 100))},
        }


class Sender:
    """One keep-alive HTTPS connection, reopened only if the server closes it."""

    def __init__(self, port: int, certificate: Path, endpoint: str, key_header: str) -> None:
        self._context = ssl.create_default_context(cafile=str(certificate))
        self._port = port
        self._endpoint = endpoint
        self._key_header = key_header
        self._conn: http.client.HTTPSConnection | None = None

    def send(self, key: str, body: bytes) -> int:
        if self._conn is None:
            self._conn = http.client.HTTPSConnection("127.0.0.1", self._port, context=self._context,
                                                     timeout=TIMEOUT_SECONDS)
        try:
            self._conn.request("POST", self._endpoint, body=body, headers={
                "Content-Type": "application/json", self._key_header: key})
            response = self._conn.getresponse()
            response.read()
        except (OSError, http.client.HTTPException):
            self.close()
            raise
        if response.getheader("Connection", "").lower() == "close":
            self.close()
        return response.status

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None


def run(make_sender: Callable[[], Sender], next_request: Callable[[int], tuple[str, bytes]], *,
        senders: int, seconds: float, rate: float | None) -> Results:
    """Runs `senders` threads for `seconds`. rate is the total a second, or None for flat out."""
    results = Results()
    lock = threading.Lock()
    deadline = time.monotonic() + seconds
    interval = senders / rate if rate else 0.0

    def one(index: int) -> None:
        sender = make_sender()
        due = time.monotonic() + index * (interval / senders)
        count = 0
        while time.monotonic() < deadline:
            if interval:
                time.sleep(max(0.0, due - time.monotonic()))
                due += interval
            key, body = next_request(index * 1_000_000 + count)
            count += 1
            started = time.perf_counter()
            try:
                status = sender.send(key, body)
            except (OSError, http.client.HTTPException) as error:
                with lock:
                    results.errors[type(error).__name__] += 1
                continue
            elapsed = (time.perf_counter() - started) * 1000
            with lock:
                results.latencies_ms.append(elapsed)
                results.statuses[status] += 1
        sender.close()

    started = time.monotonic()
    threads = [threading.Thread(target=one, args=(index,), daemon=True) for index in range(senders)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=seconds + 60)
    results.seconds = time.monotonic() - started
    return results


class LockSampler:
    """Samples Postgres every 100 ms for sessions waiting on a lock, while a run is going."""

    INTERVAL_SECONDS = 0.1
    QUERY = """SELECT count(*), coalesce(max(extract(epoch FROM clock_timestamp() - state_change)) * 1000, 0)
                 FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"""

    def __init__(self, connect: Callable) -> None:
        self._connect = connect
        self._stop = threading.Event()
        self.samples: list[tuple[int, float]] = []
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(self, *_exc) -> None:
        self._stop.set()
        self._thread.join(timeout=10)

    def _loop(self) -> None:
        with self._connect() as conn:
            conn.autocommit = True
            while not self._stop.is_set():
                waiting, longest = conn.execute(self.QUERY).fetchone()
                self.samples.append((int(waiting), float(longest)))
                time.sleep(self.INTERVAL_SECONDS)

    def summary(self) -> dict:
        waiting = [count for count, _ in self.samples]
        return {"samples": len(self.samples),
                "samples_with_waiters": sum(1 for count in waiting if count),
                "max_waiting_sessions": max(waiting, default=0),
                "longest_wait_ms": round(max((ms for _, ms in self.samples), default=0.0), 1)}
