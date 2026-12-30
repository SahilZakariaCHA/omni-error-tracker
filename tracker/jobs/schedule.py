"""The jobs, and the schedule beat runs: celery --quiet -A jobs.schedule beat --schedule /tmp/beat

Loads no Django settings, so beat needs the broker URL and no password or secret. Beat doesn't load
the tasks either, so what is set on them can't reach it: each entry carries its own queue and expiry.
"""

import os
from dataclasses import dataclass
from typing import Any

from celery import Celery
from celery.beat import PersistentScheduler, ScheduleEntry
from celery.schedules import crontab
from django.core.exceptions import ImproperlyConfigured

from config.broker import celery_settings, check_broker, refuse_celery_variables
from jobs import logs  # also connects the logging setup

MINUTE = 60
DAY = 24 * 60 * MINUTE


@dataclass(frozen=True, kw_only=True)
class Job:
    """When a job runs, on which queue, as which role, and how long it may take. Times in seconds."""

    task: str
    queue: str
    role: str  # a TRACKER_DB_ROLES key
    lock: int  # its own number for the lock that keeps two runs apart. Never reuse or change one
    interval: int
    soft_limit: float
    hard_limit: float
    at: crontab | None = None  # the time of day, for a daily job

    def entry(self) -> dict[str, Any]:
        """Its schedule entry. A message nobody took within one interval is dropped: the next is due."""
        return {"task": self.task, "schedule": self.at or self.interval,
                "options": {"queue": self.queue, "expires": self.interval}}


ROLLUP = Job(task="jobs.rollup", queue="jobs", role="worker", lock=1, interval=5 * MINUTE,
             soft_limit=4 * MINUTE, hard_limit=4.5 * MINUTE)
ALERT_CHECK = Job(task="jobs.alert_check", queue="jobs", role="worker", lock=2, interval=MINUTE,
                  soft_limit=45, hard_limit=55)
SPIKE_CHECK = Job(task="jobs.spike_check", queue="jobs", role="worker", lock=3, interval=10 * MINUTE,
                  soft_limit=8 * MINUTE, hard_limit=9 * MINUTE)
AUDIT_EXPORT = Job(task="jobs.audit_export", queue="jobs", role="worker", lock=4, interval=DAY,
                   at=crontab(hour=2, minute=15),
                   soft_limit=30 * MINUTE, hard_limit=35 * MINUTE)
# It stops itself after 30 minutes and logs that it isn't finished, so its soft limit is above that.
CLEANUP = Job(task="jobs.cleanup", queue="cleanup", role="cleanup", lock=5, interval=DAY,
              at=crontab(hour=3, minute=15),
              soft_limit=35 * MINUTE, hard_limit=40 * MINUTE)
JOBS = (ROLLUP, ALERT_CHECK, SPIKE_CHECK, AUDIT_EXPORT, CLEANUP)
JOB_NAMES = frozenset(job.task for job in JOBS)


class NamingScheduler(PersistentScheduler):
    """Beat's scheduler, but its line for a job it couldn't send names the job.

    Beat keeps its entries in a file, so one could hold any text. Only a name from JOBS is logged; for
    any other entry Celery writes its own line, and the text is withheld.
    """

    def apply_entry(self, entry: ScheduleEntry, producer: Any = None) -> None:
        if entry.task not in JOB_NAMES:
            super().apply_entry(entry, producer=producer)
            return
        try:
            self.apply_async(entry, producer=producer, advance=False)
        except Exception as error:  # noqa: BLE001 - as Celery's own: one bad send must not end beat
            # Celery wraps the error in one of its own. The one underneath says what went wrong.
            logs.log_not_sent(entry.task, error.__context__ or error)


def _broker() -> tuple[str, dict[str, Any] | None]:
    url = os.environ.get("JOBS_BROKER_URL")
    if not url:
        raise ImproperlyConfigured("JOBS_BROKER_URL is not set")
    return check_broker("JOBS_BROKER_URL", url)


refuse_celery_variables(os.environ)
# No fixups: Celery's Django one would load the settings if DJANGO_SETTINGS_MODULE is set.
app = Celery("beat", fixups=[], set_as_current=False)
app.conf.update(celery_settings(*_broker()), beat_schedule={job.task: job.entry() for job in JOBS},
                beat_scheduler=NamingScheduler)
