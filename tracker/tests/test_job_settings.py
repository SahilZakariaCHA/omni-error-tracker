"""The background jobs' settings module (step 6): its checks, its broker connection and its sessions."""

import json
import os
import ssl
import subprocess
import sys
from pathlib import Path

import pytest
import redis
from celery import Celery
from django.db import connection

from tests.helpers import ROLES

TRACKER = Path(__file__).resolve().parents[1]
PASSWORD = "local-only-broker-password"
REMOTE = f"rediss://:{PASSWORD}@cache.internal.example.com:6379/1"
CA_FILE = "/run/tls/ca.crt"
RETENTION = {"EVENT_RETENTION_DAYS": (90, 730), "HOURLY_COUNT_RETENTION_DAYS": (395, 3650),
             "ALERT_LOG_RETENTION_DAYS": (395, 3650)}
OPTIONAL = [*RETENTION, "AUDIT_EXPORT_LOCK_MODE"]
# Plain values only, so they can be printed as JSON.
SHOW = ("import json; from config.settings import jobs; "
        "print(json.dumps({name: str(getattr(jobs, name)) for name in %r}))")
SESSION = """
import json, sys
import django
django.setup()
from config.database import role_cursor
with role_cursor(sys.argv[1], timeout_ms=1000) as cursor:
    cursor.execute('''SELECT current_user::text, inet_client_addr() IS NOT NULL,
                             current_setting('tcp_keepalives_idle'), current_setting('tcp_keepalives_interval'),
                             current_setting('tcp_keepalives_count')''')
    print(json.dumps(cursor.fetchone()))
"""


def run_python(code: str, *arguments: str, **changes: str | None) -> subprocess.CompletedProcess:
    """Python in a new process with the jobs' settings and these variables. None unsets one."""
    db = connection.settings_dict
    environment = {**os.environ, "DJANGO_SETTINGS_MODULE": "config.settings.jobs", "TRACKER_DB_NAME": db["NAME"],
                   "TRACKER_DB_USER": ROLES["worker"], "TRACKER_DB_PASSWORD": "local-only-worker",
                   "JOBS_BROKER_URL": "redis://127.0.0.1:56379/14", **dict.fromkeys(OPTIONAL), **changes}
    return subprocess.run([sys.executable, "-c", code, *arguments], cwd=TRACKER, capture_output=True, text=True,
                          timeout=60, env={name: value for name, value in environment.items() if value is not None},
                          check=False)


def settings_with(*names: str, **changes: str | None) -> dict[str, str]:
    run = run_python(SHOW % (names,), **changes)
    assert run.returncode == 0, run.stderr[-2000:]
    return json.loads(run.stdout)


def refusal_of(**changes: str | None) -> str:
    """The message of a start-up that must fail."""
    run = run_python("import config.settings.jobs", **changes)
    assert run.returncode != 0
    last_line = run.stderr.strip().splitlines()[-1]
    assert last_line.startswith("django.core.exceptions.ImproperlyConfigured: ")
    # The whole output, since a chained error could show the value above the last line.
    assert [value for value in changes.values() if value and len(value) > 3 and value in run.stderr] == []
    assert PASSWORD not in run.stderr
    return last_line


def test_the_defaults() -> None:
    assert settings_with(*OPTIONAL) == {
        "EVENT_RETENTION_DAYS": "90", "HOURLY_COUNT_RETENTION_DAYS": "395", "ALERT_LOG_RETENTION_DAYS": "395",
        "AUDIT_EXPORT_LOCK_MODE": "None"}


@pytest.mark.parametrize("name", RETENTION)
def test_30_days_is_the_shortest_retention(name: str) -> None:
    longest = RETENTION[name][1]
    assert settings_with(name, **{name: "30"}) == {name: "30"}
    assert settings_with(name, **{name: str(longest)}) == {name: str(longest)}
    for refused in ("29", str(longest + 1)):
        assert f"{name} must be a whole number from 30 to {longest}" in refusal_of(**{name: refused})


@pytest.mark.parametrize("name", RETENTION)
@pytest.mark.parametrize("text", ["ninety-days", "-9000", "90.55"])
def test_a_retention_that_is_no_day_count_is_refused_without_showing_it(name: str, text: str) -> None:
    assert f"{name} must be a whole number" in refusal_of(**{name: text})


@pytest.mark.parametrize("mode", ["COMPLIANCE", "GOVERNANCE"])
def test_the_two_lock_modes(mode: str) -> None:
    assert settings_with("AUDIT_EXPORT_LOCK_MODE", AUDIT_EXPORT_LOCK_MODE=mode) == {"AUDIT_EXPORT_LOCK_MODE": mode}


@pytest.mark.parametrize("mode", ["compliance", "LEGAL_HOLD", "Compliance "])
def test_any_other_lock_mode_is_refused(mode: str) -> None:
    """A mistyped mode must not quietly export files without a lock."""
    assert "AUDIT_EXPORT_LOCK_MODE must be COMPLIANCE or GOVERNANCE" in refusal_of(AUDIT_EXPORT_LOCK_MODE=mode)


def test_the_broker_is_required() -> None:
    assert "JOBS_BROKER_URL is not set" in refusal_of(JOBS_BROKER_URL=None)


@pytest.mark.parametrize("url", [
    f"redis://:{PASSWORD}@cache.internal.example.com:6379/1", "http://127.0.0.1:6379/1",
    f"{REMOTE}?ssl_cert_reqs=none", f"{REMOTE}?ssl_check_hostname=false",
    f"{REMOTE}?ssl_ca_certs={CA_FILE}&ssl_cert_reqs=none",
    # Kombu reads these from the URL too, over what the settings say.
    f"{REMOTE}?ssl=x", f"{REMOTE}?transport=memory", f"{REMOTE}?virtual_host=0",
    # It takes what follows a semicolon as a second broker to fall back on.
    f"{REMOTE};redis://198.51.100.5:6379/1",
    # Python's parser drops these characters, and Celery's doesn't, so the two could read two hosts.
    " redis://127.0.0.1:56379/14", "\n" * 8 + "redis://127.0.0.1:56379/14", "redis://127.0.0.1\t:56379/14",
    # Unlike the receiver's, the broker's certificate is always checked.
    "rediss://127.0.0.1:6379/1?ssl_cert_reqs=none",
])
def test_a_broker_url_that_asks_for_less_is_refused(url: str) -> None:
    message = refusal_of(JOBS_BROKER_URL=url)
    assert "JOBS_BROKER_URL" in message
    assert "RECEIVER_REDIS_URL" not in message


def broker_connection(**changes: str) -> redis.connection.Connection:
    """The connection Celery would open to the broker, built by its own code but never opened."""
    code = ("import json; from config.settings import jobs; "
            "print(json.dumps([jobs.JOBS_BROKER_URL, jobs.JOBS_BROKER_USE_SSL]))")
    run = run_python(code, **changes)
    assert run.returncode == 0, run.stderr[-2000:]
    url, use_ssl = json.loads(run.stdout)
    app = Celery(broker=url)
    app.conf.broker_use_ssl = use_ssl
    transport = app.connection_for_write().transport
    channel = object.__new__(transport.Channel)  # its __init__ would connect
    channel.connection = transport
    parameters = channel._connparams()
    return redis.ConnectionPool(**parameters).make_connection()


@pytest.mark.parametrize(("query", "ca_file"), [("", None), (f"?ssl_ca_certs={CA_FILE}", CA_FILE)])
def test_celery_checks_the_brokers_certificate_and_host_name(query: str, ca_file: str | None) -> None:
    broker = broker_connection(JOBS_BROKER_URL=REMOTE + query)
    assert isinstance(broker, redis.SSLConnection)
    assert (broker.cert_reqs, broker.check_hostname, broker.ca_certs) == (ssl.CERT_REQUIRED, True, ca_file)
    assert (broker.host, broker.port, broker.db) == ("cache.internal.example.com", 6379, 1)
    assert broker.password == PASSWORD


def test_a_local_broker_needs_no_tls() -> None:
    broker = broker_connection(JOBS_BROKER_URL="redis://127.0.0.1:56379/14")
    assert not isinstance(broker, redis.SSLConnection)
    assert (broker.host, broker.db) == ("127.0.0.1", 14)


@pytest.mark.django_db
@pytest.mark.parametrize("role", ["worker", "cleanup"])
def test_postgres_drops_a_lost_jobs_session_within_about_a_minute(role: str) -> None:
    """Read back over TCP, where Postgres answers with the socket's own values."""
    run = run_python(SESSION, role, TRACKER_DB_USER=ROLES[role], TRACKER_DB_PASSWORD=f"local-only-{role}")
    assert run.returncode == 0, run.stderr[-2000:]
    assert json.loads(run.stdout) == [ROLES[role], True, "30", "10", "3"]


def test_a_job_gives_up_on_a_database_that_stops_answering() -> None:
    code = "import json; from config.settings import jobs; print(json.dumps(jobs.DATABASES['default']['OPTIONS']))"
    options = json.loads(run_python(code).stdout)
    assert (options["connect_timeout"], options["tcp_user_timeout"]) == (2, 5000)
