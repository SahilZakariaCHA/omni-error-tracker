"""The two workers' Celery app, with Django's settings (config/settings/jobs.py).

    celery --quiet -A jobs.celery_app worker -Q jobs -c 2       (as tracker_worker)
    celery --quiet -A jobs.celery_app worker -Q cleanup -c 1    (as tracker_cleanup)
"""

import os
from typing import Any

from celery import Celery
from celery.signals import worker_init
from django.conf import settings

from config.broker import celery_settings, refuse_celery_variables
from jobs import logs  # noqa: F401  (connects the logging setup)
from jobs.schedule import JOBS

refuse_celery_variables(os.environ)
app = Celery("jobs", include=["jobs.tasks"], set_as_current=False)
app.conf.update(
    celery_settings(settings.JOBS_BROKER_URL, settings.JOBS_BROKER_USE_SSL),
    # Take one message at a time, so a job never waits behind a long one while a process is free.
    worker_prefetch_multiplier=1,
)


@worker_init.connect
def check_queue(**_: Any) -> None:
    """A worker starts only if it reads the one queue whose jobs run as its own database role.

    On any other queue every job would fail or none would arrive, and an idle worker logs nothing.
    Celery swallows an ordinary error from a signal handler, so this exits. It runs before the logging
    setup, so the message is shown. It names no queue the command gave.
    """
    login = settings.DATABASES["default"]["USER"]
    own = {job.queue for job in JOBS if settings.TRACKER_DB_ROLES[job.role] == login}
    if len(own) != 1 or set(app.amqp.queues.consume_from) != own:
        raise SystemExit("A worker must read exactly one queue, the one for its database role: "
                         "-Q jobs for the worker role, -Q cleanup for the cleanup role")
