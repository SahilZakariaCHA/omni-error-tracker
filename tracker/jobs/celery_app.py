"""The two workers' Celery app, with Django's settings (config/settings/jobs.py).

    celery --quiet -A jobs.celery_app worker -Q jobs -c 2       (as tracker_worker)
    celery --quiet -A jobs.celery_app worker -Q cleanup -c 1    (as tracker_cleanup)
"""

import os

from celery import Celery
from django.conf import settings

from config.broker import celery_settings, refuse_celery_variables
from jobs import logs  # noqa: F401  (connects the logging setup)

refuse_celery_variables(os.environ)
app = Celery("jobs", include=["jobs.tasks"], set_as_current=False)
app.conf.update(
    celery_settings(settings.JOBS_BROKER_URL, settings.JOBS_BROKER_USE_SSL),
    # Take one message at a time, so a job never waits behind a long one while a process is free.
    worker_prefetch_multiplier=1,
)
