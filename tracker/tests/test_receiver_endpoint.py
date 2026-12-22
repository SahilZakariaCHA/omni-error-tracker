"""The receiver's endpoint: keys, rate limit and every check before the write (phase 3 of step 4).

Requests run as tracker_receiver. The write itself is phase 4; here it is replaced by a recorder.
"""

import io
import json
import logging
import uuid

import pytest
from django.conf import settings as django_settings
from django.db import OperationalError
from django.test import Client

from errors.models import App
from receiver import keys_lookup, services, store
from receiver.contract import Contract
from receiver.keys_lookup import KeyCache, KeyInfo
from receiver.ratelimit import redis_client
from tests.receiver_support import (
    HTTP_CASES,
    a_key,
    an_app_named,
    as_receiver,
    envelope,
    key_ring,
    payload,
    revoke,
    send,
)

pytestmark = pytest.mark.django_db
GOOD = "good/request.json"
REQUEST_LOG = "receiver.requests"


@pytest.fixture(autouse=True)
def fresh_receiver():
    """Each test starts with an empty key cache and empty rate-limit buckets."""
    buckets = redis_client(django_settings.RECEIVER_REDIS_URL)
    services.reset()
    buckets.flushdb()
    yield
    services.reset()
    buckets.flushdb()


@pytest.fixture
def writes(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    recorded: list[dict] = []

    def record(key: KeyInfo, report: dict, fingerprint: str, scrubbed: bool) -> bool:
        recorded.append({"key": key, "report": report, "fingerprint": fingerprint, "scrubbed": scrubbed})
        return True

    monkeypatch.setattr(store, "write", record)
    return recorded


@pytest.fixture
def database_down(monkeypatch: pytest.MonkeyPatch):
    """Every receiver statement fails as if Postgres were unreachable."""
    def down():
        raise OperationalError("connection refused")

    def switch() -> None:
        monkeypatch.setattr(store, "_cursor", down)

    return switch


@pytest.fixture
def client() -> Client:
    return Client(raise_request_exception=False)


def answer(response) -> tuple[int, dict]:
    return response.status_code, json.loads(response.content)


# Every HTTP case without stored results (those need the real write: phase 4).

PLAIN_CASES = [case for case in HTTP_CASES["cases"] if "stored" not in case]


@pytest.mark.parametrize("case", PLAIN_CASES, ids=lambda case: case["name"])
def test_http_case(client: Client, writes: list, database_down, case: dict) -> None:
    ring = key_ring()
    for request in case["requests"]:
        if request.get("database") == "down":
            database_down()
        response = send(client, ring[request["key"]], payload(request["payload"]),
                        headers=request.get("request_headers"),
                        content_length=request.get("content_length", "correct"))
        expected = request["expect"]
        assert answer(response) == (expected["status"], envelope(expected["code"]))
        for header in expected.get("headers", []):
            assert header in response.headers
        assert response["Content-Type"] == "application/json"


# Keys.

def test_every_rejected_key_gets_the_same_answer(client: Client) -> None:
    ring = key_ring()
    inactive_app = an_app_named("sample-app-off", active=False)
    ring["inactive"] = a_key(inactive_app.name)[1]
    responses = [send(client, ring[state], payload(GOOD))
                 for state in ("missing", "malformed", "unknown", "revoked", "inactive")]
    assert {response.status_code for response in responses} == {401}
    assert {response.content for response in responses} == {json.dumps(envelope("unauthorized")).encode()}
    assert len({tuple(sorted(response.headers)) for response in responses}) == 1


@pytest.mark.parametrize("key", [None, "oek_short", "not-a-key", "oek_" + "a" * 44])
def test_a_missing_or_malformed_key_needs_no_database(client: Client, django_assert_num_queries,
                                                      key: str | None) -> None:
    with django_assert_num_queries(0):
        response = send(client, key, payload(GOOD), as_role=False)
    assert response.status_code == 401


def test_a_found_key_is_cached(client: Client, writes: list, database_down) -> None:
    _, plain = a_key()
    assert send(client, plain, payload(GOOD)).status_code == 202
    database_down()
    assert send(client, plain, payload(GOOD)).status_code == 202
    assert len(writes) == 2


def test_a_key_not_found_is_never_cached(client: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    ring = key_ring()
    lookups: list[str] = []
    real = store.find_key
    monkeypatch.setattr(store, "find_key", lambda key_hash: lookups.append(key_hash) or real(key_hash))
    for _ in range(2):
        assert send(client, ring["unknown"], payload(GOOD)).status_code == 401
        assert send(client, ring["revoked"], payload(GOOD)).status_code == 401
    assert len(lookups) == 4


class FakeClock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


INFO = KeyInfo(key_id=1, app_id=2, app="sample-app", environment="production", key_hash="ab" * 32)


def test_the_cache_expires() -> None:
    clock = FakeClock()
    cache = KeyCache(30, clock=clock)
    cache.put(INFO)
    clock.now += 29.9
    assert cache.get(INFO.key_hash) == INFO
    clock.now += 0.1
    assert cache.get(INFO.key_hash) is None


def test_a_zero_cache_time_caches_nothing() -> None:
    cache = KeyCache(0)
    cache.put(INFO)
    assert cache.get(INFO.key_hash) is None


def test_the_cache_holds_the_hash_never_the_key() -> None:
    cache = KeyCache(30)
    row, plain = a_key()
    with as_receiver():
        found = keys_lookup.find(plain, cache, secret=django_settings.KEY_HASH_SECRET)
    assert found is not None and found.key_id == row.pk
    assert plain not in repr(cache.__dict__)


# Database down.

@pytest.mark.parametrize("state", ["unknown", "revoked", "valid", "valid_staging"])
def test_database_down_gives_503_for_any_key_it_must_look_up(client: Client, database_down, state: str) -> None:
    ring = key_ring()
    database_down()
    assert answer(send(client, ring[state], payload(GOOD))) == (503, envelope("unavailable"))


# Rate limit.

def test_over_the_limit_gets_429_with_retry_after(client: Client, writes: list, settings) -> None:
    settings.RECEIVER_RATE_BURST = 2
    settings.RECEIVER_RATE_PER_SECOND = 0.001
    services.reset()
    _, plain = a_key()
    assert [send(client, plain, payload(GOOD)).status_code for _ in range(2)] == [202, 202]
    response = send(client, plain, payload(GOOD))
    assert answer(response) == (429, envelope("rate_limited"))
    assert response["Retry-After"] == "60"


def test_redis_down_lets_reports_through_by_default(client: Client, writes: list, settings) -> None:
    settings.RECEIVER_REDIS_URL = "redis://127.0.0.1:1/0"
    services.reset()
    _, plain = a_key()
    assert send(client, plain, payload(GOOD)).status_code == 202


def test_redis_down_refuses_reports_when_set_to_fail_closed(client: Client, writes: list, settings) -> None:
    settings.RECEIVER_REDIS_URL = "redis://127.0.0.1:1/0"
    settings.RECEIVER_RATE_LIMIT_FAIL_OPEN = False
    services.reset()
    _, plain = a_key()
    response = send(client, plain, payload(GOOD))
    assert answer(response) == (429, envelope("rate_limited"))
    assert response["Retry-After"] == "60"


# Headers and body.

@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"Content-Type": "APPLICATION/JSON"}, 202),
        ({"Content-Type": "application/json; charset=UTF-8"}, 202),
        ({"Content-Type": "application/json;charset=utf-8"}, 202),
        ({"Content-Type": "application/json; charset=utf-8; boundary=x"}, 400),
        ({"Content-Type": "application/json; charset=utf-16"}, 400),
        ({"Content-Type": "application/json;"}, 400),
        ({"Content-Type": "application/jsonx"}, 400),
        ({"Content-Type": "application/problem+json"}, 400),
        ({"Content-Type": ""}, 400),
        ({"Content-Encoding": "identity"}, 400),
        ({"Content-Encoding": "br"}, 400),
    ],
)
def test_content_type_and_encoding(client: Client, writes: list, headers: dict, expected: int) -> None:
    _, plain = a_key()
    response = send(client, plain, payload(GOOD), headers=headers)
    assert answer(response) == (expected, envelope(None if expected == 202 else "bad_request"))


@pytest.mark.parametrize("length", ["+100", "-1", "1e3", " 100", "100 ", "0x10", "", "99999999999999999999"])
def test_content_length_must_be_plain_digits(client: Client, length: str) -> None:
    _, plain = a_key()
    response = send(client, plain, payload(GOOD), content_length=length)
    assert answer(response) == (400, envelope("bad_request"))


def test_a_body_shorter_than_its_content_length_is_refused(client: Client) -> None:
    _, plain = a_key()
    body = payload(GOOD)
    response = send(client, plain, body, content_length=str(len(body) + 10))
    assert answer(response) == (400, envelope("bad_request"))


def test_a_longer_body_is_read_only_up_to_its_content_length(client: Client, writes: list) -> None:
    _, plain = a_key()
    body = payload(GOOD)
    response = send(client, plain, body + b"   trailing", content_length=str(len(body)))
    assert response.status_code == 202


class ExplodingStream(io.RawIOBase):
    def read(self, *_args) -> bytes:
        raise AssertionError("the body was read")

    readline = read


@pytest.mark.parametrize(("key_state", "expected"), [("valid", 413), ("unknown", 401), ("over_limit", 429)])
def test_the_body_is_never_read_before_its_size_is_accepted(client: Client, key_state: str, expected: int) -> None:
    ring = key_ring()
    response = send(client, ring[key_state], b"", content_length="40000", stream=ExplodingStream())
    assert response.status_code == expected


def test_only_post_is_accepted(client: Client) -> None:
    _, plain = a_key()
    response = send(client, plain, payload(GOOD), method="GET")
    assert answer(response) == (405, envelope("bad_request"))
    assert response["Allow"] == "POST"


def test_other_paths_get_a_fixed_404(client: Client, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG):
        response = client.get("/patients/000-12-3456/")
    assert answer(response) == (404, envelope("bad_request"))
    assert "000-12-3456" not in caplog.text


def test_the_endpoint_never_adds_a_slash(client: Client) -> None:
    response = client.post("/api/errors/v1/events/", data=payload(GOOD), content_type="application/json")
    assert response.status_code == 404


# Counters on 400 (D7).

def counters(name: str) -> tuple[int, int]:
    app = App.objects.get(name=name)
    return app.invalid_report_count, app.app_mismatch_count


def test_an_invalid_report_counts_on_the_keys_app(client: Client) -> None:
    ring = key_ring()
    assert send(client, ring["valid_other_app"], payload("bad/unknown_field.json")).status_code == 400
    assert counters("sample-app-two") == (1, 0)
    assert counters("sample-app") == (0, 0)


def test_an_app_mismatch_counts_on_the_keys_app(client: Client) -> None:
    ring = key_ring()
    assert answer(send(client, ring["valid_other_app"], payload(GOOD)))[1] == envelope("app_mismatch")
    assert counters("sample-app-two") == (0, 1)
    assert counters("sample-app") == (0, 0)


@pytest.mark.parametrize("name", ["bad/truncated_json.json", "oversized/one_byte_over.json"])
def test_other_failures_are_not_counted(client: Client, name: str) -> None:
    ring = key_ring()
    send(client, ring["valid"], payload(name))
    assert counters("sample-app") == (0, 0)


def test_a_failed_counter_update_still_answers_400(client: Client, monkeypatch: pytest.MonkeyPatch,
                                                  caplog: pytest.LogCaptureFixture) -> None:
    ring = key_ring()

    def fail(_app_id: int, _code: str) -> None:
        raise store.Unavailable("OperationalError sqlstate=- constraint=-")

    monkeypatch.setattr(store, "add_to_counter", fail)
    with caplog.at_level(logging.INFO):
        assert answer(send(client, ring["valid"], payload("bad/unknown_field.json"))) == (
            400, envelope("invalid_report"))
    assert "counter update failed (OperationalError sqlstate=- constraint=-)" in caplog.text


# What reaches the write.

def test_the_write_gets_the_scrubbed_report_and_its_fingerprint(client: Client, writes: list) -> None:
    from receiver.contract import load

    ring = key_ring()
    assert send(client, ring["valid"], payload("fake_phi/receiver/task_ssn.json")).status_code == 202
    [write] = writes
    contract = load(django_settings.CONTRACT_V1_DIR)
    expected, changed = contract.scrub(contract.parse(payload("fake_phi/receiver/task_ssn.json")))
    assert write["report"] == expected and write["scrubbed"] is changed is True
    assert write["fingerprint"] == contract.fingerprint(expected)
    assert (write["key"].app, write["key"].environment) == ("sample-app", "production")


def test_a_failed_write_gives_503(client: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_args) -> bool:
        raise store.Unavailable("QueryCanceled sqlstate=57014 constraint=-")

    monkeypatch.setattr(store, "write", fail)
    _, plain = a_key()
    assert answer(send(client, plain, payload(GOOD))) == (503, envelope("unavailable"))


# Unexpected errors, the request ID and the log line.

def test_an_unexpected_error_gives_503_and_logs_only_its_class(client: Client, monkeypatch: pytest.MonkeyPatch,
                                                              caplog: pytest.LogCaptureFixture) -> None:
    def explode(*_args) -> None:
        raise RuntimeError("No record for Jane Testpatient 000-12-3456")

    monkeypatch.setattr(Contract, "scrub", explode)
    _, plain = a_key()
    with caplog.at_level(logging.DEBUG):
        assert answer(send(client, plain, payload(GOOD))) == (503, envelope("unavailable"))
    assert "unexpected error (RuntimeError)" in caplog.text
    assert "Jane" not in caplog.text and "000-12-3456" not in caplog.text


def test_each_answer_has_a_new_request_id_and_never_echoes_one(client: Client) -> None:
    incoming = "req-000-12-3456"
    responses = [send(client, None, payload(GOOD), headers={"X-Request-ID": incoming}) for _ in range(2)]
    ids = [response["X-Request-ID"] for response in responses]
    assert len(set(ids)) == 2
    assert all(uuid.UUID(value).version == 4 for value in ids)


def test_one_fixed_log_line_per_request(client: Client, writes: list, caplog: pytest.LogCaptureFixture) -> None:
    row, plain = a_key()
    with caplog.at_level(logging.DEBUG, logger="receiver"):
        accepted = send(client, plain, payload(GOOD))
        refused = send(client, None, payload(GOOD))
    lines = [record for record in caplog.records if record.name == REQUEST_LOG]
    assert len(lines) == 2
    first, second = (record.getMessage() for record in lines)
    assert first.startswith(f"report status=202 code=- key_id={row.pk} app=sample-app latency_ms=")
    assert first.endswith(f" request_id={accepted['X-Request-ID']}")
    assert second.startswith("report status=401 code=unauthorized key_id=- app=- latency_ms=")
    assert second.endswith(f" request_id={refused['X-Request-ID']}")


def test_logs_hold_no_key_and_no_hash(client: Client, writes: list, caplog: pytest.LogCaptureFixture) -> None:
    ring = key_ring()
    revoked = ring["revoked"]
    with caplog.at_level(logging.DEBUG):
        for state in ("valid", "unknown", "malformed", "over_limit"):
            send(client, ring[state], payload(GOOD))
        send(client, revoked, payload(GOOD))
    from errors.keys import hash_key

    for state in ("valid", "unknown", "over_limit"):
        assert ring[state] not in caplog.text
        assert hash_key(ring[state], django_settings.KEY_HASH_SECRET) not in caplog.text
    assert revoked not in caplog.text


def test_a_revoked_key_works_until_the_cache_expires(client: Client, writes: list) -> None:
    """The documented revocation delay (RECEIVER_KEY_CACHE_SECONDS, a team question)."""
    row, plain = a_key()
    assert send(client, plain, payload(GOOD)).status_code == 202
    revoke(row)
    assert send(client, plain, payload(GOOD)).status_code == 202
    services.get_key_cache().clear()
    assert send(client, plain, payload(GOOD)).status_code == 401
