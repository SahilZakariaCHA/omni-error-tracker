"""The receiver under load (phase 6 of step 4): a measurement, not a gate (plan D11).

Run on purpose only: cd tracker && ../.venv/bin/pytest -m load --no-cov -s
Writes docs/decisions/receiver-load-test/results.json. Fake data only.
"""

import json
import platform
import random
import subprocess
from pathlib import Path

import pytest
from django.conf import settings

from errors.models import App, Event, Issue
from receiver.ratelimit import redis_client
from tests import live_receiver
from tests.helpers import COMMITTING_APPS, admin_connection
from tests.load_driver import LockSampler, Sender, report, run
from tests.receiver_support import ENDPOINT, PROTOCOL, a_key

pytestmark = [pytest.mark.load, pytest.mark.django_db(transaction=True, available_apps=COMMITTING_APPS)]

RESULTS = live_receiver.TRACKER.parent / "docs" / "decisions" / "receiver-load-test" / "results.json"
APPS = 12
STEADY_RATE = 120
STEADY_SECONDS = 30
STEADY_SENDERS = 12
STORM_SENDERS = 16
STORM_SECONDS = 10
# gthread keeps connections alive; gunicorn's default sync worker closes each one.
WORKER_ARGS = ["--worker-class", "gthread", "--workers", "4", "--threads", "4", "--keep-alive", "35"]
# The per-key limit is lifted, so the test measures the database rather than the limiter.
LIFTED_LIMIT = {"RECEIVER_RATE_PER_SECOND": "10000", "RECEIVER_RATE_BURST": "100000"}


def self_signed(folder: Path) -> tuple[Path, Path]:
    certificate, key = folder / "cert.pem", folder / "key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                    "-nodes", "-keyout", str(key), "-out", str(certificate), "-days", "2", "-subj", "/CN=localhost",
                    "-addext", "subjectAltName=IP:127.0.0.1"], check=True, capture_output=True)
    return certificate, key


@pytest.fixture
def server(tmp_path: Path):
    redis_client(settings.RECEIVER_REDIS_URL).flushdb()
    tls = self_signed(tmp_path)
    live = live_receiver.start(tmp_path / "receiver.log", tls=tls, extra_env=LIFTED_LIMIT,
                               worker_args=WORKER_ARGS)
    yield live, tls[0]
    live.stop()


def test_receiver_load(server) -> None:
    live, certificate = server
    keys = [a_key(f"load-app-{number}")[1] for number in range(1, APPS + 1)]

    def make_sender() -> Sender:
        return Sender(live.port, certificate, ENDPOINT, PROTOCOL["key_header"])

    rng = random.Random(42)
    with LockSampler(admin_connection) as steady_locks:
        steady = run(make_sender, lambda n: (keys[n % APPS], report(f"load-app-{n % APPS + 1}", rng)),
                     senders=STEADY_SENDERS, seconds=STEADY_SECONDS, rate=STEADY_RATE)
    steady_stored = Event.objects.count()

    _, storm_key = a_key("storm-app")
    storm_body = report("storm-app", random.Random(7), event_id=False)
    with LockSampler(admin_connection) as storm_locks:
        storm = run(make_sender, lambda _n: (storm_key, storm_body), senders=STORM_SENDERS,
                    seconds=STORM_SECONDS, rate=None)
    storm_issue = Issue.objects.filter(app__name="storm-app").first()
    storm_events = Event.objects.filter(app__name="storm-app").count()

    results = {
        "machine": {"platform": platform.platform(), "python": platform.python_version()},
        "server": {"gunicorn": WORKER_ARGS, "tls": "self-signed, TLS from the system default",
                   "rate_limit": "lifted to measure the database", "statement_timeout_ms":
                   settings.RECEIVER_STATEMENT_TIMEOUT_MS},
        "steady": {**steady.summary(), "target_per_second": STEADY_RATE, "apps": APPS,
                   "stored_events": steady_stored, "locks": steady_locks.summary()},
        "storm_on_one_issue": {**storm.summary(), "senders": STORM_SENDERS, "stored_events": storm_events,
                               "issues": Issue.objects.filter(app__name="storm-app").count(),
                               "issue_event_count": storm_issue.event_count if storm_issue else 0,
                               "locks": storm_locks.summary()},
    }
    RESULTS.parent.mkdir(parents=True, exist_ok=True)
    RESULTS.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(results, indent=2))  # the measurement is the output

    # Nothing lost: every 202 is stored, and only 202s.
    assert steady.statuses[202] == steady_stored and set(steady.statuses) == {202}
    assert storm_issue is not None and results["storm_on_one_issue"]["issues"] == 1
    assert storm.statuses[202] == storm_events == storm_issue.event_count and set(storm.statuses) == {202}
    assert not steady.errors and not storm.errors
    assert App.objects.filter(name__startswith="load-app-").count() == APPS
