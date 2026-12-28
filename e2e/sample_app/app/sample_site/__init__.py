# So that sample-web's tasks use this app and its broker too.
from .celery import app as celery_app

__all__ = ["celery_app"]
