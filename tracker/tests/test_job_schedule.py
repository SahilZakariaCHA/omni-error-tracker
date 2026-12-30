"""The Celery app and the schedule beat runs (step 6): intervals, queues, expiry, limits and the broker."""

import json

import pytest
from celery.beat import Scheduler

from jobs.celery_app import app as worker_app
from jobs.schedule import app as beat_app
from tests.helpers import ROLES
from tests.jobs_support import beat_environment, broker, run, worker_environment
from tests.live_receiver import SilentDatabase

MINUTE = 60
DAY = 24 * 60 * MINUTE
# Section 5 of the plan, written out again: job, interval, queue, soft limit, hard limit. In seconds.
PLAN = {
    "jobs.rollup": (5 * MINUTE, "jobs", 4 * MINUTE, 4.5 * MINUTE),
    "jobs.alert_check": (MINUTE, "jobs", 45, 55),
    "jobs.spike_check": (10 * MINUTE, "jobs", 8 * MINUTE, 9 * MINUTE),
    "jobs.audit_export": (DAY, "jobs", 30 * MINUTE, 35 * MINUTE),
    "jobs.cleanup": (DAY, "cleanup", 35 * MINUTE, 40 * MINUTE),
}
DAILY = {"jobs.audit_export": (2, 15), "jobs.cleanup": (3, 15)}
CLEANUPS_OWN_STOP = 30 * MINUTE
OTHER_BROKER = "redis://:other-broker-password@127.0.0.1:1/9"

# What beat's app and the broker connection it would really use look like, from a new process.
SHOW_BEAT = """
import json, sys
from jobs.schedule import app
connections = [app.connection_for_read().as_uri(), app.connection_for_write().as_uri()]
from django.conf import settings
print(json.dumps({"entries": sorted(app.conf.beat_schedule), "connections": connections,
                  "backend": app.conf.result_backend, "django_configured": settings.configured,
                  "loaded": sorted(name for name in sys.modules
                                   if name.startswith(("config.settings", "jobs.", "django.db")))}))
"""
SHOW_WORKER = """
import json
from jobs.celery_app import app
print(json.dumps([app.connection_for_read().as_uri(), app.connection_for_write().as_uri()]))
"""


def entries() -> dict[str, dict]:
    """The schedule by task name, as Celery's own scheduler loads it."""
    loaded = beat_app.conf.beat_schedule.values()
    assert len({entry["task"] for entry in loaded}) == len(loaded)
    return {entry["task"]: entry for entry in loaded}


def registered() -> dict:
    worker_app.loader.import_default_modules()
    return {name: task for name, task in worker_app.tasks.items() if not name.startswith("celery.")}


def test_exactly_the_scheduled_jobs_exist() -> None:
    assert set(entries()) == set(PLAN) == set(registered())


@pytest.mark.parametrize("name", PLAN)
def test_a_jobs_interval_queue_expiry_and_limits(name: str) -> None:
    interval, queue, soft, hard = PLAN[name]
    entry, task = entries()[name], registered()[name]
    if name in DAILY:
        hour, minute = DAILY[name]
        schedule = entry["schedule"]
        assert (schedule.hour, schedule.minute) == ({hour}, {minute})
        assert (len(schedule.day_of_week), len(schedule.day_of_month), len(schedule.month_of_year)) == (7, 31, 12)
    else:
        assert entry["schedule"] == interval
    assert entry["options"] == {"queue": queue, "expires": interval}
    assert (task.soft_time_limit, task.time_limit) == (soft, hard)


@pytest.mark.parametrize("name", PLAN)
def test_a_message_carries_no_arguments(name: str) -> None:
    assert not entries()[name].get("args")
    assert not entries()[name].get("kwargs")
    registered()[name].__header__()  # raises TypeError if the job needs an argument
    with pytest.raises(TypeError):
        registered()[name].__header__("an argument")


@pytest.mark.parametrize("name", PLAN)
def test_a_job_stops_before_its_message_would_run_again(name: str) -> None:
    interval = PLAN[name][0]
    task = registered()[name]
    assert task.soft_time_limit < task.time_limit < interval


def test_cleanup_can_log_incomplete_before_celery_stops_it() -> None:
    cleanup = registered()["jobs.cleanup"]
    assert CLEANUPS_OWN_STOP < cleanup.soft_time_limit < cleanup.time_limit


def test_only_cleanup_is_in_the_cleanup_queue() -> None:
    assert [name for name, entry in entries().items() if entry["options"]["queue"] == "cleanup"] == ["jobs.cleanup"]


@pytest.mark.parametrize("app", [worker_app, beat_app], ids=["workers", "beat"])
def test_the_settings_both_apps_share(app) -> None:
    conf = app.conf
    assert (conf.task_serializer, conf.accept_content, conf.result_backend) == ("json", ["json"], None)
    assert (conf.timezone, conf.enable_utc, conf.task_ignore_result) == ("UTC", True, True)
    assert not conf.task_always_eager


@pytest.mark.parametrize("name", PLAN)
def test_a_job_is_acknowledged_early_and_never_retried(name: str) -> None:
    """The next scheduled run repeats the work."""
    task = registered()[name]
    assert not task.acks_late
    assert not getattr(task, "autoretry_for", ())
    assert task.ignore_result


@pytest.fixture
def empty_broker():
    client = broker()
    client.flushdb()
    yield client
    client.flushdb()


def test_beats_messages_reach_their_queues_with_an_expiry(empty_broker) -> None:
    """Sent by beat's own scheduler to a real Redis, with no worker running."""
    scheduler = Scheduler(app=beat_app)
    sent = [entry for entry in scheduler.schedule.values() if entry.task in PLAN]
    assert len(sent) == len(PLAN)
    for entry in sent:
        scheduler.apply_async(entry, advance=False)

    found = {}
    for queue in ("jobs", "cleanup", "celery"):
        for raw in empty_broker.lrange(queue, 0, -1):
            headers = json.loads(raw)["headers"]
            assert headers["expires"]
            found[headers["task"]] = queue
    assert found == {name: queue for name, (_, queue, _, _) in PLAN.items()}
    assert empty_broker.llen("celery") == 0


def test_beat_needs_only_the_broker_url() -> None:
    """No Django settings, database driver, password or secret: the schedule loads without them."""
    result = run("-c", SHOW_BEAT, environment=beat_environment())
    assert result.returncode == 0, result.stderr[-2000:]
    shown = json.loads(result.stdout)
    assert len(shown["entries"]) == len(PLAN)
    assert shown["django_configured"] is False
    assert shown["loaded"] == ["jobs.logs", "jobs.schedule"]


def test_beat_ignores_djangos_settings_when_they_are_named() -> None:
    """The shared image may set DJANGO_SETTINGS_MODULE. Beat must not load what it names."""
    result = run("-c", SHOW_BEAT + "app.loader.import_default_modules()\n",
                 environment=beat_environment(DJANGO_SETTINGS_MODULE="config.settings.jobs"))
    assert result.returncode == 0, result.stderr[-2000:]
    assert json.loads(result.stdout)["loaded"] == ["jobs.logs", "jobs.schedule"]


COMMANDS = {
    "workers": (["-m", "celery", "--quiet", "-A", "jobs.celery_app", "worker", "-Q", "jobs", "-c", "1"],
                worker_environment),
    "beat": (["-m", "celery", "--quiet", "-A", "jobs.schedule", "beat", "--schedule", "/nonexistent/beat"],
             beat_environment),
}


@pytest.mark.parametrize("service", COMMANDS)
@pytest.mark.parametrize("variable", [
    "CELERY_BROKER_URL", "CELERY_BROKER_READ_URL", "CELERY_BROKER_WRITE_URL", "CELERY_RESULT_BACKEND",
    # Celery's command line reads these two without the prefix.
    "BROKER_URL", "RESULT_BACKEND",
    # And these by its prefix alone, for the options --broker and --config.
    "CELERY_BROKER", "CELERY_CONFIG_MODULE",
])
def test_celerys_own_variables_stop_a_service_from_starting(service: str, variable: str) -> None:
    """Celery reads them before its settings, so any of them would go around the check."""
    arguments, environment = COMMANDS[service]
    result = run(*arguments, environment=environment(**{variable: OTHER_BROKER}))
    assert result.returncode != 0
    output = result.stdout + result.stderr
    assert "must not be set" in output
    assert "other-broker-password" not in output


@pytest.mark.parametrize("variable", ["CELERY_BROKER_URL", "CELERY_BROKER_READ_URL", "CELERY_BROKER_WRITE_URL"])
@pytest.mark.parametrize(("code", "environment"), [(SHOW_WORKER, worker_environment), (SHOW_BEAT, beat_environment)],
                         ids=["workers", "beat"])
def test_no_connection_can_be_made_to_a_broker_celery_was_given(code: str, environment, variable: str) -> None:
    """The app itself refuses to load, however it is started."""
    result = run("-c", code, environment=environment(**{variable: OTHER_BROKER}))
    assert result.stdout == ""  # the broker it would have used
    assert f"{variable} must not be set" in result.stderr


@pytest.mark.parametrize("option", ["--broker", "--result-backend"])
@pytest.mark.parametrize("service", COMMANDS)
def test_celerys_broker_option_stops_a_service_too(service: str, option: str) -> None:
    arguments, environment = COMMANDS[service]
    result = run(*arguments[:2], option, OTHER_BROKER, *arguments[2:], environment=environment())
    assert result.returncode != 0
    assert "must not be set" in result.stdout + result.stderr


@pytest.mark.parametrize(("code", "environment"), [(SHOW_WORKER, worker_environment), (SHOW_BEAT, beat_environment)],
                         ids=["workers", "beat"])
def test_both_use_the_checked_broker_url(code: str, environment) -> None:
    result = run("-c", code, environment=environment())
    assert result.returncode == 0, result.stderr[-2000:]
    shown = json.loads(result.stdout)
    connections = shown["connections"] if isinstance(shown, dict) else shown
    # Celery writes an empty password as ":**".
    assert connections == ["redis://:**@127.0.0.1:56379/14"] * 2


@pytest.mark.parametrize(("code", "environment"), [(SHOW_WORKER, worker_environment), (SHOW_BEAT, beat_environment)],
                         ids=["workers", "beat"])
def test_both_refuse_an_unchecked_broker_url(code: str, environment) -> None:
    result = run("-c", code, environment=environment(JOBS_BROKER_URL="redis://cache.internal.example.com:6379/1"))
    assert result.returncode != 0
    assert "JOBS_BROKER_URL must use rediss://" in result.stderr


def worker_command(*options: str) -> list[str]:
    return ["-m", "celery", "--quiet", "-A", "jobs.celery_app", "worker", "-c", "1", *options]


@pytest.mark.parametrize(("login", "options"), [
    ("worker", []),  # Celery's default queue, which nothing sends to: the worker would sit idle for ever
    ("cleanup", []),
    ("worker", ["-Q", "cleanup"]),
    ("cleanup", ["-Q", "jobs"]),
    ("worker", ["-Q", "jobs,cleanup"]),
    ("worker", ["-Q", "jobs,celery"]),
    ("worker", ["-Q", "jobs", "-X", "jobs"]),
    ("worker", ["-Q", "Fake-Patient-Zebra-1234"]),
    ("owner", ["-Q", "jobs"]),
    ("receiver", ["-Q", "cleanup"]),
])
def test_a_worker_refuses_any_queue_but_its_roles_own(login: str, options: list[str]) -> None:
    result = run(*worker_command(*options), environment=worker_environment(TRACKER_DB_USER=ROLES[login]))
    assert result.returncode not in (0, None)
    output = result.stdout + result.stderr
    assert "must read exactly one queue" in output
    assert "Zebra" not in output
    assert "Traceback" not in output


# Builds the worker as its command does, up to the point where it would connect.
BUILD_WORKER = """
import sys
from jobs.celery_app import app
app.Worker(queues=[sys.argv[1]], concurrency=1, quiet=True)
sys.__stdout__.write(",".join(app.amqp.queues.consume_from))
"""


@pytest.mark.parametrize(("login", "queue"), [("worker", "jobs"), ("cleanup", "cleanup")])
def test_a_worker_accepts_its_roles_own_queue(login: str, queue: str) -> None:
    result = run("-c", BUILD_WORKER, queue, environment=worker_environment(TRACKER_DB_USER=ROLES[login]))
    assert (result.returncode, result.stdout) == (0, queue), result.stderr[-2000:]


SEND = "from jobs.%s import app; app.send_task('probe.never_run', queue='probe', retry=False)"


@pytest.mark.parametrize(("module", "environment"), [("celery_app", worker_environment),
                                                     ("schedule", beat_environment)], ids=["workers", "beat"])
def test_a_broker_that_stops_answering_gives_an_error(module: str, environment) -> None:
    """Without a timeout beat waits on it for ever, and every job stops with no line in any log."""
    silent = SilentDatabase()
    try:
        result = run("-c", SEND % module, environment=environment(
            JOBS_BROKER_URL=f"redis://127.0.0.1:{silent.port}/14"))
    finally:
        silent.close()
    assert result.returncode != 0
    assert "Timeout" in result.stderr
