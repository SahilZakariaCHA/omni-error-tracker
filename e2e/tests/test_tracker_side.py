"""The receiver, Postgres and Redis in Compose, joined by verified TLS (docs/plans/step-5.md, phase 2a)."""

import uuid

import psycopg
import pytest
import redis
from stack import DIRECT_APP, Stack, good_report

BUCKET_PREFIX = "omni-error-tracker:rate:v1:"
LIMITER_WARNING = "rate limit store unavailable"
WITHHELD = "details withheld"
WORKERS = 2
# Plenty to reach both gunicorn workers, and few enough to stay well under the rate limit.
MOST_REPORTS = 40
AUDIT_TABLES = ("audit_log", "audit_exports")
AUDIT_FUNCTIONS = ("audit_append_only", "audit_actor_from_session")


def receiver_connections(stack: Stack) -> int:
    """Redis clients that are neither this test (through the published port) nor the health check."""
    with stack.redis() as store:
        own = store.client_info()["addr"].rpartition(":")[0]
        hosts = [client["addr"].rpartition(":")[0] for client in store.client_list()]
    return len([host for host in hosts if host not in (own, "127.0.0.1")])


def test_a_report_without_a_key_gets_401(stack: Stack) -> None:
    reply = stack.post_expecting_401(good_report(), key=None)

    assert (reply.status, reply.body) == (401, {"success": False, "data": None, "error": "unauthorized"})


def test_a_good_report_gets_202_and_is_stored_once(stack: Stack) -> None:
    report = good_report()

    reply = stack.post(report, key=stack.keys[DIRECT_APP])

    assert (reply.status, reply.body) == (202, {"success": True, "data": None, "error": None})
    with stack.admin() as admin:
        rows = admin.execute("""SELECT a.name, e.environment, i.error_type FROM events e
                                  JOIN apps a ON a.id = e.app_id JOIN issues i ON i.id = e.issue_id
                                 WHERE e.event_id = %s""", [report["event_id"]]).fetchall()
    assert rows == [(DIRECT_APP, "development", "ValueError")]


def test_the_receivers_database_sessions_are_its_own_role_over_tls(stack: Stack) -> None:
    assert stack.post(good_report(), key=stack.keys[DIRECT_APP]).status == 202

    with stack.admin() as admin:
        sessions = admin.execute("""SELECT a.usename, s.ssl, s.version FROM pg_stat_activity a
                                      JOIN pg_stat_ssl s USING (pid)
                                     WHERE a.backend_type = 'client backend' AND a.usename <> 'postgres'"""
                                 ).fetchall()
    assert set(sessions) == {("tracker_receiver", True, "TLSv1.3")}


def test_the_rate_limit_uses_redis(stack: Stack) -> None:
    """Both workers must have made their own first TLS connection: that is the slow one, and the
    limiter gives Redis only 100 ms before it lets reports through unchecked."""
    for _ in range(MOST_REPORTS):
        assert stack.post(good_report(), key=stack.keys[DIRECT_APP]).status == 202
        if receiver_connections(stack) >= WORKERS:
            break
    assert receiver_connections(stack) >= WORKERS

    with stack.admin() as admin:
        key_id = admin.execute("SELECT k.id FROM app_keys k JOIN apps a ON a.id = k.app_id WHERE a.name = %s",
                               [DIRECT_APP]).fetchone()[0]
    with stack.redis() as store:
        assert f"{BUCKET_PREFIX}{key_id}" in store.keys("*")
    log = stack.log("receiver")
    assert "report status=202" in log
    assert LIMITER_WARNING not in log


def test_postgres_refuses_a_connection_without_tls(stack: Stack) -> None:
    with pytest.raises(psycopg.OperationalError, match="no encryption"):
        stack.admin(sslmode="disable")


def test_redis_refuses_a_connection_without_tls(stack: Stack) -> None:
    host, port = stack.address("redis", 6379)
    plain = redis.Redis(host=host, port=port, password=stack.secrets["E2E_REDIS_PASSWORD"], socket_timeout=5)
    with plain, pytest.raises(redis.ConnectionError):
        plain.ping()


def test_redis_refuses_a_client_without_the_password(stack: Stack) -> None:
    with stack.redis(password=None) as stranger, pytest.raises(redis.AuthenticationError):
        stranger.ping()


def test_the_database_has_been_secured(stack: Stack) -> None:
    with stack.admin() as admin:
        tables = admin.execute("SELECT tablename, tableowner FROM pg_tables WHERE tablename = ANY(%s)",
                               [list(AUDIT_TABLES)]).fetchall()
        functions = admin.execute("SELECT proname, pg_get_userbyid(proowner) FROM pg_proc WHERE proname = ANY(%s)",
                                  [list(AUDIT_FUNCTIONS)]).fetchall()
    assert dict(tables) == dict.fromkeys(AUDIT_TABLES, "tracker_audit_owner")
    assert dict(functions) == dict.fromkeys(AUDIT_FUNCTIONS, "tracker_audit_owner")


def test_the_local_only_role_rights_are_gone(stack: Stack) -> None:
    """The development init file lets the owner create databases and become other roles."""
    with stack.admin() as admin:
        can_create, memberships = admin.execute(
            """SELECT rolcreatedb, (SELECT count(*) FROM pg_auth_members WHERE member = r.oid)
                 FROM pg_roles r WHERE rolname = 'tracker_owner'""").fetchone()
        passwords = admin.execute("""SELECT rolname FROM pg_authid
                                      WHERE rolname LIKE 'tracker%' AND rolpassword IS NOT NULL""").fetchall()
    assert (can_create, memberships) == (False, 0)
    assert {name for (name,) in passwords} == {"tracker_owner", "tracker_receiver"}


def test_ports_are_published_on_loopback_only(stack: Stack) -> None:
    published = {(container.service, address) for container in stack.containers()
                 for address in container.published_addresses}

    assert published == {(service, "127.0.0.1") for service in ("receiver", "postgres", "redis", "sample-web")}


@pytest.mark.parametrize("service", ["receiver", "sample-web", "sample-worker"])
def test_the_apps_run_without_root_or_a_writable_image(stack: Stack, service: str) -> None:
    [container] = [container for container in stack.containers() if container.service == service]

    assert container.user not in ("", "0", "root")
    assert container.read_only


def test_gunicorn_starts_without_a_complaint(stack: Stack) -> None:
    """Its problems are logged as fixed text, so any such line is worth a look."""
    assert WITHHELD not in stack.log("receiver")


def test_an_unknown_key_gets_401(stack: Stack) -> None:
    unknown = "oek_" + uuid.uuid4().hex + "A" * 11

    assert stack.post_expecting_401(good_report(), key=unknown).status == 401
