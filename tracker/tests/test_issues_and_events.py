"""Phase 3: issues and events, including the races the receiver will rely on."""

import threading
import time
import uuid

import pytest
from django.db import IntegrityError, connection, transaction

from errors.models import ISSUE_STATUSES, Event, Issue

from .helpers import (
    COMMITTING_APPS,
    FINGERPRINT,
    FRAMES,
    WHEN,
    an_app,
    an_event,
    an_issue,
    refused,
    run_together,
)

pytestmark = pytest.mark.django_db


def test_an_event_needs_an_issue() -> None:
    app = an_app()
    assert refused(lambda: Event.objects.create(
        issue_id=999_999, app=app, environment="production", frames=FRAMES, timestamp=WHEN))


@pytest.mark.parametrize("field, value", [("environment", "staging"), ("app", "other-app")])
def test_an_event_must_match_its_issues_app_and_environment(field: str, value: str) -> None:
    issue = an_issue(an_app())
    other = an_app("other-app")
    changes = {"app_id": other.pk} if field == "app" else {"environment": value}
    assert refused(lambda: an_event(issue, **changes))


def test_duplicate_fingerprint_is_refused() -> None:
    app = an_app()
    an_issue(app)
    assert refused(lambda: an_issue(app))


def test_same_fingerprint_in_another_app_or_environment_is_a_new_issue() -> None:
    app = an_app()
    an_issue(app)
    an_issue(app, environment="staging")
    an_issue(an_app("other-app"))
    assert Issue.objects.count() == 3


def test_duplicate_event_id_is_refused() -> None:
    issue = an_issue(an_app())
    event_id = uuid.uuid4()
    an_event(issue, event_id=event_id)
    assert refused(lambda: an_event(issue, event_id=event_id))


def test_same_event_id_in_another_environment_is_allowed() -> None:
    app = an_app()
    event_id = uuid.uuid4()
    an_event(an_issue(app), event_id=event_id)
    an_event(an_issue(app, environment="staging"), event_id=event_id)


def test_many_events_without_an_event_id_are_allowed() -> None:
    issue = an_issue(an_app())
    for _ in range(3):
        an_event(issue, event_id=None)
    assert Event.objects.filter(event_id__isnull=True).count() == 3


def test_deleting_an_issue_that_has_events_fails() -> None:
    issue = an_issue(an_app())
    an_event(issue)

    def delete() -> None:
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM issues WHERE id = %s", [issue.pk])

    assert refused(delete)


@pytest.mark.parametrize(
    "fingerprint", ["ab" * 32, "v1:" + "AB" * 32, "v1:" + "ab" * 31, "v2:" + "ab" * 32, "v1:" + "g" * 64]
)
def test_bad_fingerprint_is_refused(fingerprint: str) -> None:
    assert refused(lambda: an_issue(an_app(), fingerprint=fingerprint))


def test_statuses() -> None:
    assert set(ISSUE_STATUSES) == {"unresolved", "resolved", "ignored"}
    assert refused(lambda: an_issue(an_app(), status="closed"))


def test_new_issues_start_unresolved_with_no_events_counted() -> None:
    issue = Issue.objects.get(pk=an_issue(an_app()).pk)
    assert (issue.status, issue.event_count) == ("unresolved", 0)


def test_resolved_exactly_when_resolved_at_is_set() -> None:
    app = an_app()
    assert refused(lambda: an_issue(app, status="resolved"))
    assert refused(lambda: an_issue(app, resolved_at=WHEN, resolved_by="subject-1"))
    assert refused(lambda: an_issue(app, status="resolved", resolved_at=WHEN))
    an_issue(app, status="resolved", resolved_at=WHEN, resolved_by="subject-1")


def test_first_seen_cannot_be_after_last_seen() -> None:
    assert refused(lambda: an_issue(an_app(), first_seen="2026-12-21T11:00:00Z"))


def test_event_count_cannot_be_negative() -> None:
    assert refused(lambda: an_issue(an_app(), event_count=-1))


FRAME = FRAMES[0]


@pytest.mark.parametrize(
    "frames",
    [
        {"file": "x"}, "frames", 1, None, [FRAME] * 51,
        [1], ["frame"], [None], [[FRAME]],
        [{k: v for k, v in FRAME.items() if k != "line"}],
        [{**FRAME, "locals": {"x": 1}}],
        [{**FRAME, "message": "fake message"}],
        [{**FRAME, "file": 1}], [{**FRAME, "function": None}],
        [{**FRAME, "line": "10"}], [{**FRAME, "in_app": "yes"}],
        [FRAME, {**FRAME, "extra": True}],
        [{**FRAME, "line": 1.5}], [{**FRAME, "line": -3}], [{**FRAME, "line": 0}],
        [{**FRAME, "line": 1e30}], [{**FRAME, "line": 10_000_000}],
        [{**FRAME, "file": "f" * 201}], [{**FRAME, "function": "f" * 129}],
    ],
)
def test_frames_must_be_an_array_of_at_most_50_contract_frames(frames: object) -> None:
    issue = an_issue(an_app())
    assert refused(lambda: an_event(issue, frames=frames))


def test_a_json_null_is_refused_by_the_frames_check_itself() -> None:
    issue = an_issue(an_app())

    def insert() -> None:
        with connection.cursor() as cursor:
            cursor.execute("""INSERT INTO events (issue_id, app_id, environment, frames, timestamp)
                              VALUES (%s, %s, 'production', 'null'::jsonb, now())""", [issue.pk, issue.app_id])

    with pytest.raises(IntegrityError, match="events_frames_valid"), transaction.atomic():
        insert()


def test_the_frame_keys_are_the_contracts() -> None:
    import json
    from pathlib import Path

    from django.conf import settings

    schema = json.loads((Path(settings.CONTRACT_V1_DIR) / "report.schema.json").read_text())
    frame = schema["$defs"]["frame"]
    assert set(frame["required"]) == set(frame["properties"]) == set(FRAME)
    assert frame["additionalProperties"] is False


@pytest.mark.parametrize("line", [None, 1, 9_999_999])
def test_valid_frames_are_accepted(line) -> None:
    an_event(an_issue(an_app()), frames=[{**FRAME, "line": line}, {**FRAME, "in_app": False}])


def test_frames_at_the_contracts_length_limits_are_accepted() -> None:
    an_event(an_issue(an_app()), frames=[{**FRAME, "file": "f" * 200, "function": "f" * 128}])


def test_fifty_frames_are_allowed() -> None:
    an_event(an_issue(an_app()), frames=[FRAMES[0]] * 50)


def test_received_at_is_set_by_the_database() -> None:
    def clock():
        with connection.cursor() as cursor:
            cursor.execute("SELECT clock_timestamp()")
            return cursor.fetchone()[0]

    issue = an_issue(an_app())
    before = clock()
    event = Event.objects.get(pk=an_event(issue).pk)
    after = clock()
    with connection.cursor() as cursor:
        cursor.execute("""SELECT column_default FROM information_schema.columns
                          WHERE table_name = 'events' AND column_name = 'received_at'""")
        assert cursor.fetchone()[0].lower() == "statement_timestamp()"
    assert before <= event.received_at <= after
    assert event.scrubbed is False


def test_on_conflict_insert_uses_the_partial_index() -> None:
    issue = an_issue(an_app())
    event_id = uuid.uuid4()
    sql = """
        INSERT INTO events (issue_id, app_id, environment, event_id, frames, timestamp)
        VALUES (%s, %s, %s, %s, '[]', now())
        ON CONFLICT (app_id, environment, event_id) WHERE event_id IS NOT NULL DO NOTHING
        RETURNING id
    """
    with connection.cursor() as cursor:
        cursor.execute(sql, [issue.pk, issue.app_id, issue.environment, event_id])
        assert cursor.fetchone() is not None
        cursor.execute(sql, [issue.pk, issue.app_id, issue.environment, event_id])
        assert cursor.fetchone() is None


def test_events_hold_only_contract_fields() -> None:
    with connection.cursor() as cursor:
        cursor.execute("SELECT column_name FROM information_schema.columns WHERE table_name = 'events'")
        columns = {row[0] for row in cursor.fetchall()}
    assert columns == {"id", "issue_id", "app_id", "environment", "event_id", "task", "route",
                       "frames", "timestamp", "received_at", "scrubbed"}


def test_constraint_errors_are_integrity_errors() -> None:
    """The receiver tells duplicates from outages by this, so a refusal must never look like an outage."""
    app = an_app()
    an_issue(app)
    with pytest.raises(IntegrityError), transaction.atomic():
        an_issue(app)


# Concurrency: real connections, released together, committing for real.

ISSUE_UPSERT = """
    INSERT INTO issues (app_id, environment, fingerprint, error_type, first_seen, last_seen)
    VALUES (%s, 'production', %s, 'ValueError', now(), now())
    ON CONFLICT (app_id, environment, fingerprint) DO NOTHING
"""


@pytest.mark.django_db(transaction=True, available_apps=COMMITTING_APPS)
def test_twenty_connections_inserting_one_issue_make_one_row() -> None:
    app = an_app()
    errors = run_together(20, lambda conn: conn.execute(ISSUE_UPSERT, [app.pk, FINGERPRINT]))
    assert errors == []
    assert Issue.objects.count() == 1


@pytest.mark.django_db(transaction=True, available_apps=COMMITTING_APPS)
def test_twenty_connections_inserting_one_event_id_make_one_event() -> None:
    issue = an_issue(an_app())
    event_id = uuid.uuid4()
    sql = """
        INSERT INTO events (issue_id, app_id, environment, event_id, frames, timestamp)
        VALUES (%s, %s, 'production', %s, '[]', now())
        ON CONFLICT (app_id, environment, event_id) WHERE event_id IS NOT NULL DO NOTHING
    """
    errors = run_together(20, lambda conn: conn.execute(sql, [issue.pk, issue.app_id, event_id]))
    assert errors == []
    assert Event.objects.count() == 1


@pytest.mark.django_db(transaction=True, available_apps=COMMITTING_APPS)
def test_writes_locking_issue_then_app_all_commit_with_exact_counts() -> None:
    """The step 4 transaction, 20 at once on one issue: lock the issue, then the app. Nothing lost."""
    issue = an_issue(an_app())

    def write(conn) -> None:
        with conn.transaction():
            conn.execute("SET LOCAL lock_timeout = '10s'")
            conn.execute("SELECT id FROM issues WHERE id = %s FOR UPDATE", [issue.pk])
            conn.execute("""INSERT INTO events (issue_id, app_id, environment, event_id, frames, timestamp)
                            VALUES (%s, %s, 'production', %s, '[]', now())""",
                         [issue.pk, issue.app_id, uuid.uuid4()])
            conn.execute("UPDATE issues SET event_count = event_count + 1, last_seen = now() WHERE id = %s",
                         [issue.pk])
            conn.execute("SELECT id FROM apps WHERE id = %s FOR UPDATE", [issue.app_id])
            conn.execute("UPDATE apps SET scrubbed_count = scrubbed_count + 1 WHERE id = %s", [issue.app_id])

    assert run_together(20, write) == []
    issue.refresh_from_db()
    issue.app.refresh_from_db()
    assert (issue.event_count, issue.app.scrubbed_count, Event.objects.count()) == (20, 20, 20)


@pytest.mark.django_db(transaction=True, available_apps=COMMITTING_APPS)
def test_locking_in_opposite_orders_is_caught_as_a_deadlock() -> None:
    """Shows the test above could fail: the reverse order on one side deadlocks."""
    # Long enough that both sides hold their first lock before asking for the second
    # (Postgres checks for deadlocks after its default deadlock_timeout of 1 s).
    hold_seconds = 0.5
    issue = an_issue(an_app())
    orders = [("issues", "apps"), ("apps", "issues")]
    ids = {"issues": issue.pk, "apps": issue.app_id}
    turn = iter(range(2))
    lock = threading.Lock()

    def write(conn) -> None:
        with lock:
            first, second = orders[next(turn)]
        with conn.transaction():
            conn.execute(f"SELECT id FROM {first} WHERE id = %s FOR UPDATE", [ids[first]])
            time.sleep(hold_seconds)
            conn.execute(f"SELECT id FROM {second} WHERE id = %s FOR UPDATE", [ids[second]])

    errors = run_together(2, write)
    assert len(errors) == 1
    assert "deadlock detected" in str(errors[0])
