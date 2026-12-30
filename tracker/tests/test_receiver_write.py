"""The receiver's one-transaction write, as tracker_receiver (phase 4 of step 4)."""

import json
import logging
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime

import psycopg
import pytest
from django.conf import settings as django_settings
from django.db import connection, transaction
from django.test import Client
from django.utils import timezone

from errors.models import App, Event, Issue, IssueHourlyCount
from jobs.rollup import COUNT_ONE_HOUR, HOUR
from receiver import services, store
from receiver.contract import Contract
from receiver.ratelimit import redis_client
from tests.helpers import COMMITTING_APPS, ROLES, raw_connection
from tests.receiver_support import (
    HTTP_CASES,
    MANIFEST,
    a_key,
    as_receiver,
    envelope,
    key_ring,
    payload,
    send,
)

GOOD = "good/request.json"
FAKE_SSN = "000-12-3456"


@pytest.fixture(autouse=True)
def fresh_receiver():
    buckets = redis_client(django_settings.RECEIVER_REDIS_URL)
    services.reset()
    buckets.flushdb()
    yield
    services.reset()
    buckets.flushdb()


@pytest.fixture
def client() -> Client:
    return Client(raise_request_exception=False)


def contract() -> Contract:
    return services.get_contract()


def report_of(name: str) -> dict:
    return contract().parse(payload(name))


def write(key, report: dict) -> bool:
    """Scrubs, fingerprints and writes as the receiver does, as tracker_receiver."""
    scrubbed, changed = contract().scrub(report)
    with as_receiver():
        return store.write(key, scrubbed, contract().fingerprint(scrubbed), changed)


def key_info(app: str = "sample-app", environment: str = "production"):
    from receiver.keys_lookup import KeyInfo

    row, _ = a_key(app, environment)
    return KeyInfo(key_id=row.pk, app_id=row.app_id, app=app, environment=environment, key_hash=row.key_hash)


def answer(response) -> tuple[int, dict]:
    return response.status_code, json.loads(response.content)


# Stored HTTP cases, replayed in-process against the real write.

STORED_CASES = [case for case in HTTP_CASES["cases"] if "stored" in case]


@pytest.mark.django_db
@pytest.mark.parametrize("case", STORED_CASES, ids=lambda case: case["name"])
def test_stored_http_case(client: Client, monkeypatch: pytest.MonkeyPatch, case: dict) -> None:
    ring = key_ring()
    real_cursor = store._cursor
    for request in case["requests"]:
        if request.get("database") == "down":
            monkeypatch.setattr(store, "_cursor", _down)
        else:
            monkeypatch.setattr(store, "_cursor", real_cursor)
        services.get_key_cache().clear()
        response = send(client, ring[request["key"]], payload(request["payload"]))
        expected = request["expect"]
        assert answer(response) == (expected["status"], envelope(expected["code"]))
    stored = case["stored"]
    assert Event.objects.count() == stored["events"]
    assert Issue.objects.count() == stored["issues"]
    assert {name: App.objects.get(name=name).scrubbed_count for name in stored["scrubbed_count"]} == (
        stored["scrubbed_count"])


def _down():
    from django.db import OperationalError

    raise OperationalError("connection refused")


# Every manifest payload through the endpoint, and what is stored for each 202.

def pointer_set(report: dict, pointer: str, value) -> dict:
    copy = json.loads(json.dumps(report))
    parts = pointer.lstrip("/").split("/")
    target = copy
    for part in parts[:-1]:
        target = target[int(part)] if isinstance(target, list) else target[part]
    target[int(parts[-1]) if isinstance(target, list) else parts[-1]] = value
    return copy


@pytest.mark.django_db
@pytest.mark.parametrize("entry", MANIFEST["payloads"],
                         ids=lambda entry: ("KNOWN-GAP " if entry["known_gap"] else "") + entry["file"])
def test_manifest_payload(client: Client, entry: dict) -> None:
    spec = entry.get("key", MANIFEST["default_key"])
    _, plain = a_key(spec["app"], spec["environment"])
    response = send(client, plain, payload(entry["file"]))
    assert answer(response) == (entry["status"], envelope(entry["code"]))
    if entry["status"] != 202:
        assert Event.objects.count() == 0
        return
    report = report_of(entry["file"])
    for pointer, value in entry["after_scrub"].items():
        report = pointer_set(report, pointer, value)
    event = Event.objects.get()
    assert event.task == report.get("task")
    assert event.route == report["route"]
    assert event.frames == report["frames"]
    assert event.timestamp == datetime.fromisoformat(report["timestamp"])
    assert event.event_id == (uuid.UUID(report["event_id"]) if "event_id" in report else None)
    assert event.scrubbed is entry["scrubbed"]
    assert event.issue.error_type == report["error_type"]
    assert event.issue.fingerprint == contract().fingerprint(report)
    assert App.objects.get(name=spec["app"]).scrubbed_count == int(entry["scrubbed"])


# The transaction, step by step.

@pytest.mark.django_db
def test_a_new_issue_and_its_event() -> None:
    key = key_info()
    before = timezone.now()
    assert write(key, report_of(GOOD)) is True
    issue = Issue.objects.get()
    event = Event.objects.get()
    assert (issue.app_id, issue.environment, issue.event_count, issue.status) == (
        key.app_id, "production", 1, "unresolved")
    assert event.issue_id == issue.pk
    assert issue.first_seen <= issue.last_seen
    # Server times, not the sender's clock (D8).
    assert issue.first_seen >= before - timezone.timedelta(seconds=5)
    assert event.received_at >= before - timezone.timedelta(seconds=5)


@pytest.mark.django_db
def test_a_second_event_joins_the_issue() -> None:
    key = key_info()
    report = report_of("good/no_optional_fields.json")
    assert write(key, report) and write(key, report)
    issue = Issue.objects.get()
    assert issue.event_count == 2
    assert Event.objects.filter(issue=issue).count() == 2


@pytest.mark.django_db
def test_a_duplicate_rolls_back_everything_including_a_new_issue() -> None:
    key = key_info()
    assert write(key, report_of(GOOD)) is True
    assert write(key, report_of("good/other_error_same_event_id.json")) is False
    assert Issue.objects.count() == 1
    assert Event.objects.count() == 1
    assert Issue.objects.get().event_count == 1


@pytest.mark.django_db
def test_a_duplicate_of_a_scrubbed_report_is_not_counted() -> None:
    key = key_info()
    report = report_of("fake_phi/receiver/route_uuid.json")
    assert write(key, report) is True
    assert write(key, report) is False
    assert App.objects.get(pk=key.app_id).scrubbed_count == 1


@pytest.mark.django_db
def test_a_resolved_issue_regresses() -> None:
    key = key_info()
    report = report_of("good/no_optional_fields.json")
    write(key, report)
    resolved_at = timezone.now()
    Issue.objects.update(status="resolved", resolved_at=resolved_at, resolved_by="subject-1")
    write(key, report)
    issue = Issue.objects.get()
    assert (issue.status, issue.resolved_at, issue.resolved_by, issue.event_count) == ("unresolved", None, None, 2)
    assert issue.regressed_at is not None and issue.regressed_at >= issue.first_seen


@pytest.mark.django_db
def test_an_unresolved_issue_is_not_marked_regressed() -> None:
    key = key_info()
    report = report_of("good/no_optional_fields.json")
    write(key, report)
    write(key, report)
    assert Issue.objects.get().regressed_at is None


@pytest.mark.django_db
def test_an_ignored_issue_stays_ignored() -> None:
    key = key_info()
    report = report_of("good/no_optional_fields.json")
    write(key, report)
    Issue.objects.update(status="ignored")
    write(key, report)
    issue = Issue.objects.get()
    assert (issue.status, issue.event_count, issue.regressed_at) == ("ignored", 2, None)


@pytest.mark.django_db
def test_last_seen_never_goes_back() -> None:
    key = key_info()
    report = report_of("good/no_optional_fields.json")
    write(key, report)
    later = timezone.now() + timezone.timedelta(hours=1)
    Issue.objects.update(last_seen=later)
    write(key, report)
    assert Issue.objects.get().last_seen == later


@pytest.mark.django_db
def test_the_same_fingerprint_in_another_environment_is_another_issue() -> None:
    report = report_of("good/no_optional_fields.json")
    write(key_info(), report)
    write(key_info(environment="staging"), {**report, "environment": "staging"})
    assert Issue.objects.count() == 2


@pytest.mark.django_db
def test_the_write_needs_no_more_than_the_receivers_grants() -> None:
    """Every statement ran as tracker_receiver: the role is still in force after a write."""
    key = key_info()
    with as_receiver():
        scrubbed, changed = contract().scrub(report_of("fake_phi/receiver/several_fields.json"))
        assert store.write(key, scrubbed, contract().fingerprint(scrubbed), changed)
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_user")
            assert cursor.fetchone()[0] == django_settings.TRACKER_DB_ROLES["receiver"]
    assert App.objects.get(pk=key.app_id).scrubbed_count == 1


# Refused rows and timeouts.

@pytest.mark.django_db
def test_a_refused_row_gives_unavailable_with_no_row_values(caplog: pytest.LogCaptureFixture) -> None:
    key = key_info()
    report = report_of(GOOD)
    bad = {**report, "frames": [{**report["frames"][0], "note": f"call {FAKE_SSN}"}]}
    with as_receiver(), pytest.raises(store.Unavailable) as caught:
        store.write(key, bad, contract().fingerprint(report), False)
    description = str(caught.value)
    assert description == "CheckViolation sqlstate=23514 constraint=events_frames_valid"
    assert Event.objects.count() == 0


@pytest.mark.django_db
def test_a_refused_row_through_the_endpoint_logs_no_values(client: Client, monkeypatch: pytest.MonkeyPatch,
                                                           caplog: pytest.LogCaptureFixture) -> None:
    real_scrub = Contract.scrub

    def leaky_scrub(self, report):
        scrubbed, changed = real_scrub(self, report)
        return {**scrubbed, "frames": [{**scrubbed["frames"][0], "note": f"call {FAKE_SSN}"}]}, changed

    monkeypatch.setattr(Contract, "scrub", leaky_scrub)
    _, plain = a_key()
    with caplog.at_level(logging.DEBUG):
        assert answer(send(client, plain, payload(GOOD))) == (503, envelope("unavailable"))
    assert "database unavailable (CheckViolation sqlstate=23514 constraint=events_frames_valid)" in caplog.text
    assert FAKE_SSN not in caplog.text
    assert "Failing row" not in caplog.text


@contextmanager
def holding_every_issue_lock():
    """Another connection holds every issue's row lock until the block ends."""
    locked = threading.Event()
    release = threading.Event()

    def hold() -> None:
        with raw_connection() as other:
            other.autocommit = False
            other.execute("SELECT id FROM issues FOR UPDATE")
            locked.set()
            release.wait(timeout=10)
            other.rollback()

    holder = threading.Thread(target=hold, daemon=True)
    holder.start()
    try:
        assert locked.wait(timeout=10)
        yield
    finally:
        release.set()
        holder.join(timeout=10)


@pytest.mark.django_db(transaction=True, available_apps=COMMITTING_APPS)
def test_a_statement_timeout_gives_unavailable(settings) -> None:
    settings.RECEIVER_STATEMENT_TIMEOUT_MS = 200
    key = key_info()
    report = report_of("good/no_optional_fields.json")
    assert write(key, report)
    with holding_every_issue_lock(), pytest.raises(
            store.Unavailable, match=r"^QueryCanceled sqlstate=57014 constraint=-$"):
        write(key, report)
    assert Issue.objects.get().event_count == 1


@pytest.mark.django_db(transaction=True, available_apps=COMMITTING_APPS)
def test_a_duplicate_is_found_without_waiting_for_the_issue_lock(settings) -> None:
    settings.RECEIVER_STATEMENT_TIMEOUT_MS = 200
    key = key_info()
    report = report_of(GOOD)
    assert write(key, report)
    with holding_every_issue_lock():
        assert write(key, report) is False
    assert (Event.objects.count(), Issue.objects.get().event_count) == (1, 1)


@pytest.mark.django_db
def test_the_unique_index_still_decides_when_the_early_check_misses(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two retries can both pass the early check at once; the index must still stop the second."""
    key = key_info()
    assert write(key, report_of(GOOD))
    monkeypatch.setattr(store, "FIND_EVENT", store.FIND_EVENT.replace("WHERE", "WHERE false AND"))
    assert write(key, report_of("good/other_error_same_event_id.json")) is False
    assert (Event.objects.count(), Issue.objects.count()) == (1, 1)


@pytest.mark.django_db
def test_an_issue_gone_before_its_lock_gives_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cleanup can delete an issue between the insert and the lock."""
    key = key_info()
    monkeypatch.setattr(store, "LOCK_ISSUE", store.LOCK_ISSUE.replace("FOR NO KEY", "AND false FOR NO KEY"))
    with pytest.raises(store.Unavailable, match=r"^IssueGone sqlstate=- constraint=-$"):
        write(key, report_of(GOOD))
    assert (Event.objects.count(), Issue.objects.count()) == (0, 0)


@pytest.mark.django_db
def test_nothing_is_written_as_any_role_but_the_receivers() -> None:
    """Logged in as another role, the column grants wouldn't hold, so the receiver stops (finding 7)."""
    report, changed = contract().scrub(report_of(GOOD))
    with pytest.raises(store.Unavailable, match=r"^WrongRole sqlstate=- constraint=-$"):
        store.write(key_info(), report, contract().fingerprint(report), changed)
    with pytest.raises(store.Unavailable, match=r"^WrongRole sqlstate=- constraint=-$"):
        store.find_key("0" * 64)
    with pytest.raises(store.Unavailable, match=r"^WrongRole sqlstate=- constraint=-$"):
        store.add_to_counter(key_info().app_id, "invalid_report")
    assert (Issue.objects.count(), Event.objects.count()) == (0, 0)
    assert App.objects.get(name="sample-app").invalid_report_count == 0


@pytest.mark.django_db(transaction=True, available_apps=COMMITTING_APPS)
def test_writes_commit_for_other_connections_to_see() -> None:
    key = key_info()
    assert write(key, report_of(GOOD))
    with raw_connection() as other:
        assert other.execute("SELECT count(*) FROM events").fetchone()[0] == 1


def test_event_times_keep_the_senders_milliseconds() -> None:
    assert store.parse_timestamp("2026-01-15T09:30:00.125Z") == datetime(2026, 1, 15, 9, 30, 0, 125000, tzinfo=UTC)


# The issue's lock beside other sessions. Each test really commits, and sees the other side waiting.

def session_as(role: str) -> psycopg.Connection:
    """A session logged in as one of the tracker's roles, with a transaction of its own."""
    db = connection.settings_dict
    return psycopg.connect(host=db["HOST"], port=db["PORT"], dbname=db["NAME"], user=ROLES[role],
                           password=f"local-only-{role}", sslmode="disable")


def in_its_own_session(pool: ThreadPoolExecutor, work: Callable[[], object]) -> Future:
    """Runs work in a thread, where Django opens a second connection, and closes that."""
    def run() -> object:
        try:
            return work()
        finally:
            connection.close()

    return pool.submit(run)


def wait_until_blocked_by(pid: int) -> None:
    """Returns once some session waits for a lock that this one holds."""
    with raw_connection() as watcher:
        for _ in range(100):
            if watcher.execute("SELECT count(*) FROM pg_stat_activity WHERE %s = ANY(pg_blocking_pids(pid))",
                               [pid]).fetchone()[0]:
                return
            time.sleep(0.02)
    raise AssertionError("nothing waited for the lock")


def backend_pid() -> int:
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_backend_pid()")
        return cursor.fetchone()[0]


@pytest.mark.django_db(transaction=True, available_apps=COMMITTING_APPS)
def test_a_report_does_not_wait_for_a_rollup_of_its_issue() -> None:
    """Storing a count locks the issue it refers to, and one hour's transaction may last 30 seconds."""
    key = key_info()
    report = report_of("good/no_optional_fields.json")
    assert write(key, report)
    hour = timezone.now().replace(minute=0, second=0, microsecond=0)
    with session_as("worker") as rollup:
        # Both hours, in case one has just begun.
        assert rollup.execute(COUNT_ONE_HOUR, {"start": hour - HOUR, "end": hour + HOUR}).rowcount == 1
        assert write(key, report)
        assert Issue.objects.get().event_count == 2
        rollup.commit()
    assert IssueHourlyCount.objects.get().count == 1


@pytest.mark.django_db(transaction=True, available_apps=COMMITTING_APPS)
@pytest.mark.parametrize("status", ["unresolved", "resolved"])
def test_two_reports_for_one_issue_wait_for_each_other_and_both_count(status: str) -> None:
    key = key_info()
    report = report_of("good/no_optional_fields.json")
    assert write(key, report)
    if status == "resolved":
        Issue.objects.update(status="resolved", resolved_at=timezone.now(), resolved_by="subject-1")
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            assert write(key, report)
            regressed_at = Issue.objects.get().regressed_at
            second = in_its_own_session(pool, lambda: write(key, report))
            wait_until_blocked_by(backend_pid())
            assert not second.done()
        assert second.result(timeout=10) is True
    issue = Issue.objects.get()
    assert (issue.event_count, Event.objects.count(), issue.status) == (3, 3, "unresolved")
    # The second report saw the first one's change, so the issue came back once.
    assert issue.regressed_at == regressed_at
    assert (regressed_at is not None) == (status == "resolved")


@pytest.mark.django_db(transaction=True, available_apps=COMMITTING_APPS)
def test_a_report_that_waits_for_a_resolve_reopens_the_issue() -> None:
    """It must read the status after the wait, or the issue would stay resolved with a new event."""
    key = key_info()
    report = report_of("good/no_optional_fields.json")
    assert write(key, report)
    with ThreadPoolExecutor(1) as pool, session_as("screens") as screens:
        screens.execute("UPDATE issues SET status = 'resolved', resolved_at = now(), resolved_by = 'subject-1'")
        second = in_its_own_session(pool, lambda: write(key, report))
        wait_until_blocked_by(screens.info.backend_pid)
        screens.commit()
        assert second.result(timeout=10) is True
    issue = Issue.objects.get()
    assert (issue.status, issue.event_count) == ("unresolved", 2)
    assert issue.regressed_at is not None


@pytest.mark.django_db(transaction=True, available_apps=COMMITTING_APPS)
def test_a_resolve_waits_once_a_report_has_read_the_status() -> None:
    """Between the two, a resolve would go unseen: the report would count on a resolved issue, not reopen it.
    Only the lock stops that, so this holds the lock and nothing more when the resolve starts."""
    key = key_info()
    report = report_of("good/no_optional_fields.json")
    assert write(key, report)
    with ThreadPoolExecutor(1) as pool, session_as("screens") as screens:
        with transaction.atomic():
            with as_receiver(), connection.cursor() as cursor:
                cursor.execute(store.LOCK_ISSUE, [key.app_id, key.environment, contract().fingerprint(report)])
                assert cursor.fetchone()[1] == "unresolved"
            resolve = pool.submit(screens.execute, "UPDATE issues SET status = 'resolved', resolved_at = now(), "
                                                   "resolved_by = 'subject-1' RETURNING event_count")
            wait_until_blocked_by(backend_pid())
            assert write(key, report)
            assert not resolve.done()
        assert resolve.result(timeout=10).fetchone() == (2,)
        screens.commit()


@pytest.mark.django_db(transaction=True, available_apps=COMMITTING_APPS)
def test_cleanup_cannot_delete_an_issue_that_is_being_written_to() -> None:
    """The lock alone stops the delete, before the event is stored. Then the new last_seen saves the issue."""
    key = key_info()
    report = report_of("good/no_optional_fields.json")
    assert write(key, report)
    Event.objects.all().delete()
    expired = timezone.now() - timezone.timedelta(days=100)
    Issue.objects.update(first_seen=expired, last_seen=expired)
    cutoff = timezone.now() - timezone.timedelta(days=90)
    with ThreadPoolExecutor(1) as pool, session_as("cleanup") as cleanup:
        with transaction.atomic():
            with as_receiver(), connection.cursor() as cursor:
                cursor.execute(store.LOCK_ISSUE, [key.app_id, key.environment, contract().fingerprint(report)])
                assert cursor.fetchone() is not None
            delete = pool.submit(cleanup.execute, "DELETE FROM issues WHERE last_seen < %s", [cutoff])
            wait_until_blocked_by(backend_pid())
            assert write(key, report)
            assert not delete.done()
        assert delete.result(timeout=10).rowcount == 0
        cleanup.commit()
    assert (Issue.objects.get().event_count, Event.objects.count()) == (2, 1)
