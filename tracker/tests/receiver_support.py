"""Sending reports to the receiver in tests, as the receiver's own database role. Fake data only."""

import io
import json
from contextlib import contextmanager
from pathlib import Path

from django.conf import settings
from django.db import connection
from django.test import Client
from django.utils import timezone

from errors.keys import create_key, generate_key
from errors.models import App, AppKey
from receiver import services
from receiver.ratelimit import BUCKET_PREFIX, redis_client
from tests.helpers import ROLES

V1 = Path(settings.CONTRACT_V1_DIR)
FIXTURES = V1 / "fixtures"
PROTOCOL = json.loads((V1 / "protocol.json").read_text(encoding="utf-8"))
HTTP_CASES = json.loads((FIXTURES / "http_cases.json").read_text(encoding="utf-8"))
MANIFEST = json.loads((FIXTURES / "manifest.json").read_text(encoding="utf-8"))
ENDPOINT = PROTOCOL["endpoint"]
KEY_META = "HTTP_" + PROTOCOL["key_header"].upper().replace("-", "_")
MALFORMED_KEY = "oek_not-a-well-formed-key"
CONTENT_LENGTHS = {"missing": "", "invalid": "twelve"}


def payload(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def envelope(code: str | None) -> dict:
    return {"success": code is None, "data": None, "error": code}


@contextmanager
def as_receiver():
    """Runs what's inside as tracker_receiver, so every statement meets the real grants.

    SET ROLE is undone when the test's transaction rolls back, and RESET ROLE runs anyway.
    """
    with connection.cursor() as cursor:
        cursor.execute(f"SET ROLE {connection.ops.quote_name(ROLES['receiver'])}")
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("RESET ROLE")


def an_app_named(name: str, *, active: bool = True) -> App:
    return App.objects.get_or_create(name=name, defaults={"display_name": "Sample app", "active": active})[0]


def a_key(app: str = "sample-app", environment: str = "production") -> tuple[AppKey, str]:
    return create_key(an_app_named(app), environment, created_by="subject-1")


def revoke(row: AppKey) -> None:
    row.revoked_at = timezone.now()
    row.revoked_by = "subject-1"
    row.save(update_fields=["revoked_at", "revoked_by"])


def empty_bucket(row: AppKey) -> None:
    """Leaves the key's bucket a minute's refill below empty, so it stays over the limit for a test.

    Taking tokens until refused isn't enough: at 20 a second a token is back within 50 ms.
    """
    client = redis_client(settings.RECEIVER_REDIS_URL)
    seconds, microseconds = client.time()
    client.hset(f"{BUCKET_PREFIX}{row.pk}", mapping={
        "tokens": str(-settings.RECEIVER_RATE_PER_SECOND * 60), "at": str(seconds + microseconds / 1_000_000)})
    assert not services.get_limiter().take(row.pk).allowed


def key_ring() -> dict[str, str | None]:
    """A plain key for every key state the HTTP cases name."""
    ring = {name: a_key(spec["app"], spec["environment"])[1] for name, spec in HTTP_CASES["keys"].items()}
    revoked, ring["revoked"] = a_key()
    revoke(revoked)
    over, ring["over_limit"] = a_key()
    empty_bucket(over)
    return {**ring, "unknown": generate_key(), "malformed": MALFORMED_KEY, "missing": None}


def send(client: Client, key: str | None, body: bytes, *, headers: dict[str, str] | None = None,
         content_length: str = "correct", stream: io.RawIOBase | None = None, method: str = "POST",
         as_role: bool = True):
    """Sends one request the way a catcher would, with each header exactly as given.

    as_role=False skips the role switch, for tests that count the receiver's own queries.
    """
    headers = {**HTTP_CASES["defaults"]["request_headers"], **(headers or {})}
    meta = {"CONTENT_TYPE": headers.pop("Content-Type", ""), "CONTENT_LENGTH": str(len(body)),
            "wsgi.input": stream or io.BytesIO(body)}
    if content_length == "chunked":
        meta.update(CONTENT_LENGTH="", HTTP_TRANSFER_ENCODING="chunked")
    elif content_length != "correct":
        meta["CONTENT_LENGTH"] = CONTENT_LENGTHS.get(content_length, content_length)
    meta.update({"HTTP_" + name.upper().replace("-", "_"): value for name, value in headers.items()})
    if key is not None:
        meta[KEY_META] = key
    if not as_role:
        return client.generic(method, ENDPOINT, **meta)
    with as_receiver():
        return client.generic(method, ENDPOINT, **meta)
