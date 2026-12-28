"""The sample app's Celery app, set up as Celery's Django guide says."""

import logging.config
import os
from typing import Any

from celery import Celery
from celery.signals import setup_logging

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "sample_site.settings")

app = Celery("sample_site")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()


@setup_logging.connect
def use_django_logging(**_: Any) -> None:
    """Keeps the LOGGING setting in the worker. Celery would otherwise print each failed task's
    name, error text and traceback in a format of its own."""
    from django.conf import settings

    logging.config.dictConfig(settings.LOGGING)
