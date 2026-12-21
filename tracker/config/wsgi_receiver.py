"""WSGI entry point for running the receiver as its own service."""

import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.receiver")

application = get_wsgi_application()
