"""The real receiver under gunicorn, logged in as tracker_receiver (phase 5 of step 4).

Every HTTP case and manifest payload over real sockets, real database-down cases, a privacy
scan of every table and the server's log, and concurrency. These tests commit, so they name
their apps (COMMITTING_APPS) and the audit tables are never truncated.
"""

import json
import re
import threading
import time
from pathlib import Path

import pytest
from django.conf import settings
from django.db import connection
from psycopg import sql

from errors.keys import hash_key
from errors.models import App, Event, Issue
from receiver import services
from receiver.contract import InvalidJson
from receiver.ratelimit import redis_client
from tests import frozen_network, live_receiver
from tests.helpers import COMMITTING_APPS, admin_connection, raw_connection
from tests.receiver_support import (
    ENDPOINT,
    FIXTURES,
    HTTP_CASES,
    MANIFEST,
    a_key,
    envelope,
    key_ring,
    payload,
)

pytestmark = pytest.mark.django_db(transaction=True, available_apps=COMMITTING_APPS)
CATCHER_INPUTS = json.loads((FIXTURES / "fake_phi" / "catcher_inputs.json").read_text(encoding="utf-8"))
SCHEMA = json.loads((Path(settings.CONTRACT_V1_DIR) / "report.schema.json").read_text(encoding="utf-8"))
CONCURRENT = 50
GOOD = "good/request.json"
FAKE_SSN = "000-12-3456"
# Every line the receiver itself writes, with nothing but fixed text, numbers, ids and codes.
RECEIVER_LINE = re.compile(
    r"report status=\d{3} code=(?:[a-z_]+|-) key_id=(?:\d+|-) app=(?:[a-z0-9-]+|-) latency_ms=\d+ "
    r"request_id=[0-9a-f-]{36}"
    r"|database unavailable \([A-Za-z]+ sqlstate=[0-9A-Z-]+ constraint=[a-z0-9_-]+\) request_id=[0-9a-f-]{36}"
    r"|counter update failed \([A-Za-z]+ sqlstate=[0-9A-Z-]+ constraint=[a-z0-9_-]+\) request_id=[0-9a-f-]{36}"
    r"|rate limit store unavailable \([A-Za-z]+\); (?:letting reports through|refusing reports)"
)
TIMESTAMP = re.compile(r"\A20[0-9]{2}-[0-9]{2}-[0-9]{2}T[0-9:.]+(?:Z|[+-][0-9]{2}:[0-9]{2})\Z")
# gunicorn's own start-up and shutdown lines, which hold no request data.
GUNICORN_LINE = re.compile(r"^\[[^\]]+\] \[\d+\] \[(?:INFO|DEBUG|WARNING)\] ")


@pytest.fixture(scope="module")
def live(django_db_setup, django_db_blocker, tmp_path_factory):
    server = live_receiver.start(tmp_path_factory.mktemp("live") / "receiver.log")
    yield server
    server.stop()


@pytest.fixture(scope="module")
def live_down(django_db_setup, django_db_blocker, tmp_path_factory):
    """The same receiver, pointed at a port where no database listens."""
    server = live_receiver.start(tmp_path_factory.mktemp("live-down") / "receiver.log",
                                 database_port=live_receiver.CLOSED_PORT)
    yield server
    server.stop()


@pytest.fixture(scope="module")
def live_silent(django_db_setup, django_db_blocker, tmp_path_factory):
    """The same receiver, pointed at a database that accepts connections and never answers."""
    database = live_receiver.SilentDatabase()
    server = live_receiver.start(tmp_path_factory.mktemp("live-silent") / "receiver.log",
                                 database_port=database.port)
    yield server
    server.stop()
    database.close()


@pytest.fixture(autouse=True)
def empty_buckets():
    buckets = redis_client(settings.RECEIVER_REDIS_URL)
    services.reset()
    buckets.flushdb()
    yield
    buckets.flushdb()
    services.reset()


# Every HTTP case, over real sockets.

@pytest.mark.parametrize("case", HTTP_CASES["cases"], ids=lambda case: case["name"])
def test_http_case_live(live, live_down, case: dict) -> None:
    ring = key_ring()
    for request in case["requests"]:
        server = live_down if request.get("database") == "down" else live
        reply = live_receiver.post(server.port, ring[request["key"]], payload(request["payload"]),
                                   request_headers=request.get("request_headers"),
                                   content_length=request.get("content_length", "correct"))
        expected = request["expect"]
        assert reply.status == expected["status"]
        if request.get("content_length") == "invalid":
            # gunicorn refuses a non-numeric Content-Length itself, before the receiver runs,
            # so the status is right but the body is gunicorn's (tracker README, known limits).
            assert reply.json() is None
            continue
        assert reply.json() == envelope(expected["code"])
        for header in expected.get("headers", []):
            assert header.lower() in reply.headers
    if "stored" in case:
        stored = case["stored"]
        assert (Event.objects.count(), Issue.objects.count()) == (stored["events"], stored["issues"])
        assert {name: App.objects.get(name=name).scrubbed_count for name in stored["scrubbed_count"]} == (
            stored["scrubbed_count"])


@pytest.mark.parametrize("state", ["unknown", "revoked", "valid", "valid_staging", "over_limit"])
def test_with_the_database_down_a_key_that_needs_looking_up_gets_503(live_down, state: str) -> None:
    ring = key_ring()
    reply = live_receiver.post(live_down.port, ring[state], payload("good/request.json"))
    assert (reply.status, reply.json()) == (503, envelope("unavailable"))


@pytest.mark.parametrize("state", ["missing", "malformed"])
def test_with_the_database_down_a_missing_or_malformed_key_gets_401(live_down, state: str) -> None:
    ring = key_ring()
    reply = live_receiver.post(live_down.port, ring[state], payload("good/request.json"))
    assert (reply.status, reply.json()) == (401, envelope("unauthorized"))


# Every manifest payload, then nothing private anywhere.

def strings_in(value, *, keys: bool = True) -> set[str]:
    found: set[str] = set()
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            found.update(item if keys else ())
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
        elif isinstance(item, str):
            found.add(item)
    return found


def at_pointer(report: dict, pointer: str):
    target = report
    for part in pointer.lstrip("/").split("/"):
        target = target[int(part)] if isinstance(target, list) else target[part]
    return target


def identifiers(report: dict) -> set[str]:
    """The fields where the known gaps live: names in code (contract README)."""
    values = [report.get(field) for field in ("error_type", "task", "route")]
    values += [frame[field] for frame in report["frames"] for field in ("file", "function")]
    return {value for value in values if isinstance(value, str)}


def private_strings(columns: set[str]) -> tuple[set[str], set[str]]:
    """(strings that must appear nowhere, known-gap strings that are expected to be stored).

    A rejected payload's string counts only if it isn't part of text that may be stored: a
    stored value ("prod" is part of "production"), a contract name or a column name.
    """
    contract = services.get_contract()
    stored: set[str] = set()
    forbidden: set[str] = set()
    gaps: set[str] = set()
    rejected: list = []
    for entry in MANIFEST["payloads"]:
        raw = payload(entry["file"])
        if entry["status"] != 202:
            try:
                rejected.append(contract.parse(raw))
            except InvalidJson:
                continue  # not JSON: no strings to collect
            continue
        report = contract.parse(raw)
        stored |= strings_in(contract.scrub(report)[0])
        forbidden |= {at_pointer(report, pointer) for pointer in entry["after_scrub"]}
        if entry["known_gap"]:
            gaps |= identifiers(report) - identifiers(contract.parse(payload("good/request.json")))
    allowed = stored | strings_in(SCHEMA) | columns
    for report in rejected:
        forbidden |= {text for text in strings_in(report) if not any(text in kept for kept in allowed)}
    for item in CATCHER_INPUTS["inputs"]:
        forbidden |= set(item["must_not_appear"])
    # Timestamps are format-checked only (contract README), and Postgres writes stored ones as
    # "+00:00", which a rejected payload also uses; they carry no patient data in these fixtures.
    return {text for text in forbidden if len(text) >= 4 and not TIMESTAMP.match(text)}, gaps


def column_names() -> set[str]:
    with admin_connection() as admin:
        return {row[0] for row in admin.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = 'public'")}


def database_dump() -> str:
    with admin_connection() as admin:
        tables = [row[0] for row in admin.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename <> 'django_migrations' "
            "ORDER BY tablename")]
        rows = [row[0] for table in tables for row in admin.execute(
            sql.SQL("SELECT row_to_json(t)::text FROM {} t").format(sql.Identifier(table)))]
    return "\n".join(rows)


def test_every_manifest_payload_live_and_nothing_private_is_kept(live) -> None:
    keys: dict[tuple[str, str], str] = {}
    for entry in MANIFEST["payloads"]:
        spec = entry.get("key", MANIFEST["default_key"])
        scope = (spec["app"], spec["environment"])
        if scope not in keys:
            keys[scope] = a_key(*scope)[1]
        reply = live_receiver.post(live.port, keys[scope], payload(entry["file"]))
        assert (entry["file"], reply.status, reply.json()) == (entry["file"], entry["status"],
                                                               envelope(entry["code"]))
    forbidden, gaps = private_strings(column_names())
    assert len(forbidden) >= 50, "the scan must have plenty to look for"
    dump, log = database_dump(), live.log()
    assert sorted(text for text in forbidden if text in dump) == []
    assert sorted(text for text in forbidden if text in log) == []
    for plain in keys.values():
        assert plain not in dump and plain not in log
        assert hash_key(plain, settings.KEY_HASH_SECRET) not in log
    assert gaps


@pytest.mark.parametrize("entry", [entry for entry in MANIFEST["payloads"] if entry["known_gap"]],
                         ids=lambda entry: "KNOWN-GAP " + entry["file"])
def test_known_gaps_are_stored_as_sent(live, entry: dict) -> None:
    """KNOWN GAP, not protection: a name in a code identifier is stored as sent (contract README).

    Each on its own, because these payloads share an event_id with good/request.json.
    """
    _, plain = a_key()
    reply = live_receiver.post(live.port, plain, payload(entry["file"]))
    assert reply.status == 202
    contract = services.get_contract()
    names = identifiers(contract.parse(payload(entry["file"]))) - identifiers(
        contract.parse(payload("good/request.json")))
    dump = database_dump()
    assert names and all(name in dump for name in names)


def test_the_server_log_holds_only_fixed_lines(live, live_down) -> None:
    ring = key_ring()
    for state in ("valid", "unknown", "malformed", "missing", "revoked", "over_limit"):
        live_receiver.post(live.port, ring[state], payload("fake_phi/receiver/several_fields.json"))
        live_receiver.post(live_down.port, ring[state], payload("fake_phi/receiver/headers.json"))
    live_receiver.request(live.port, "GET", "/patients/000-12-3456/")
    for server in (live, live_down):
        lines = [line for line in server.log().splitlines() if line.strip()]
        assert lines
        odd = [line for line in lines if not RECEIVER_LINE.fullmatch(line) and not GUNICORN_LINE.match(line)]
        assert odd == []
    assert "000-12-3456" not in live.log()


def test_a_database_that_never_answers_gives_unavailable_in_time(live_silent) -> None:
    """The connect timeout, not the operating system's, decides: well within the catcher's 10 s."""
    ring = key_ring()
    started = time.monotonic()
    reply = live_receiver.post(live_silent.port, ring["unknown"], payload(GOOD))
    elapsed = time.monotonic() - started
    assert (reply.status, reply.json()) == (503, envelope("unavailable"))
    assert elapsed < 6
    assert re.search(r"database unavailable \(ConnectionTimeout sqlstate=- constraint=-\)", live_silent.log())


def test_an_open_connection_whose_network_dies_gives_unavailable_in_time(tmp_path) -> None:
    """A kept-alive connection to a database that vanished, as after a failover or a dropped route.

    The TCP user timeout ends the health check on the dead connection and the connect timeout ends
    the reconnect: 503 within about 7 s, not after the kernel's minutes of retransmission.
    """
    _, plain = a_key()
    with frozen_network.receiver(tmp_path) as server:
        assert server.post(plain, payload(GOOD)).status == 202
        server.freeze()
        started = time.monotonic()
        reply = server.post(plain, payload("good/no_optional_fields.json"))
        elapsed = time.monotonic() - started
        log = server.log()
    assert (reply.status, reply.json()) == (503, envelope("unavailable"))
    assert elapsed < 9
    assert "database unavailable (ConnectionTimeout sqlstate=- constraint=-)" in log
    assert Event.objects.count() == 1


def test_gunicorn_withholds_what_a_client_sent(live) -> None:
    replies = [
        live_receiver.raw(live.port, b"ZQ / HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n"),
        live_receiver.raw(live.port, ENDPOINT.encode().join([b"POST ", b" HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                                                             b"Fake Patient: " + FAKE_SSN.encode() + b"\r\n\r\n"])),
        live_receiver.raw(live.port, b"POST /" + b"p" * 2000 + b" HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n"),
    ]
    assert [reply[:12] for reply in replies] == [b"HTTP/1.1 400", b"HTTP/1.1 400", b"HTTP/1.1 414"]
    log = live.log()
    assert "details withheld" in log
    for sent in ("ZQ", "Fake Patient", FAKE_SSN, "ppppp", "ip="):
        assert sent not in log


def test_a_receiver_logged_in_as_another_role_refuses_to_work(django_db_setup, tmp_path) -> None:
    """Under any other role the column grants wouldn't hold, so every report gets 503 (finding 7)."""
    owner = connection.settings_dict
    server = live_receiver.start(tmp_path / "receiver.log", extra_env={
        "TRACKER_DB_USER": owner["USER"], "TRACKER_DB_PASSWORD": owner["PASSWORD"]})
    try:
        _, plain = a_key()
        reply = live_receiver.post(server.port, plain, payload(GOOD))
        log = server.log()
    finally:
        server.stop()
    assert owner["USER"] != settings.TRACKER_DB_ROLES["receiver"]
    assert (reply.status, reply.json()) == (503, envelope("unavailable"))
    assert "database unavailable (WrongRole sqlstate=- constraint=-)" in log
    assert Event.objects.count() == 0


# Concurrency, through gunicorn's workers.

def all_at_once(count: int, send) -> list:
    barrier = threading.Barrier(count)
    results: list = [None] * count

    def one(index: int) -> None:
        barrier.wait(timeout=10)
        results[index] = send(index)

    threads = [threading.Thread(target=one, args=(index,), daemon=True) for index in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert not any(thread.is_alive() for thread in threads)
    return results


def test_identical_reports_without_event_id_make_one_issue(live) -> None:
    _, plain = a_key()
    body = payload("good/no_optional_fields.json")
    replies = all_at_once(CONCURRENT, lambda _: live_receiver.post(live.port, plain, body))
    assert {reply.status for reply in replies} == {202}
    issue = Issue.objects.get()
    assert (issue.event_count, Event.objects.count()) == (CONCURRENT, CONCURRENT)


def test_copies_of_one_event_id_store_one_event(live) -> None:
    _, plain = a_key()
    body = payload("good/request.json")
    replies = all_at_once(CONCURRENT, lambda _: live_receiver.post(live.port, plain, body))
    assert {reply.status for reply in replies} == {202}
    assert (Event.objects.count(), Issue.objects.get().event_count) == (1, 1)


def test_copies_of_a_scrubbed_report_count_once(live) -> None:
    _, plain = a_key()
    body = payload("fake_phi/receiver/route_uuid.json")
    replies = all_at_once(CONCURRENT, lambda _: live_receiver.post(live.port, plain, body))
    assert {reply.status for reply in replies} == {202}
    assert Event.objects.count() == 1
    assert App.objects.get(name="sample-app").scrubbed_count == 1


def test_regressions_counters_and_scrubbed_reports_together_never_deadlock(live) -> None:
    _, plain = a_key()
    scrubbed = json.loads(payload("fake_phi/receiver/several_fields.json"))
    scrubbed.pop("event_id", None)
    scrubbed_body = json.dumps(scrubbed).encode()
    invalid_body = payload("bad/unknown_field.json")
    stop = threading.Event()

    resolutions = []

    def keep_resolving() -> None:
        with raw_connection() as owner:
            while not stop.is_set():
                resolved = owner.execute("UPDATE issues SET status = 'resolved', resolved_at = now(), "
                                         "resolved_by = 'subject-1' WHERE status = 'unresolved'").rowcount
                if resolved:
                    resolutions.append(resolved)

    resolver = threading.Thread(target=keep_resolving, daemon=True)
    resolver.start()
    try:
        replies = all_at_once(CONCURRENT, lambda index: live_receiver.post(
            live.port, plain, scrubbed_body if index % 2 else invalid_body))
    finally:
        stop.set()
        resolver.join(timeout=10)
    assert sorted({reply.status for reply in replies}) == [202, 400]
    app = App.objects.get(name="sample-app")
    issue = Issue.objects.get()
    assert issue.event_count == CONCURRENT // 2 == app.scrubbed_count
    assert app.invalid_report_count == CONCURRENT // 2
    # The mix really happened: the issue was resolved while reports came in, and one reopened it.
    assert resolutions
    assert Issue.objects.filter(pk=issue.pk, regressed_at__isnull=False).exists()
    assert "sqlstate=40P01" not in live.log()
