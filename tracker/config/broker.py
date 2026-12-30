"""The jobs' broker (Celery's Redis): one checked URL, and TLS that is always verified.

It loads no Django settings, so beat, which runs without them, uses the same check.
"""

import ssl
from collections.abc import Mapping
from typing import Any
from urllib.parse import parse_qs, urlsplit

from django.core.exceptions import ImproperlyConfigured

from config.checks import REDIS_CA_OPTION, check_redis_url


def check_broker(variable: str, url: str) -> tuple[str, dict[str, Any] | None]:
    """The URL to give Celery as broker_url, and its broker_use_ssl (None for a local redis://).

    Celery checks no certificate unless told to. What it reads from the URL's query also wins over
    broker_use_ssl, so the query is taken off the URL, and may hold nothing but the CA file.
    """
    check_redis_url(url, variable=variable)
    if ";" in url:
        raise ImproperlyConfigured(f"{variable} must hold one URL, with any ';' written as %3B")
    parts = urlsplit(url)
    options = parse_qs(parts.query, keep_blank_values=True)
    if parts.scheme != "rediss":
        if options:
            raise ImproperlyConfigured(f"{variable} may have no options with redis://")
        return url, None
    if options.keys() - {REDIS_CA_OPTION}:
        raise ImproperlyConfigured(f"{variable} may have no option but {REDIS_CA_OPTION}")
    use_ssl = {"ssl_cert_reqs": ssl.CERT_REQUIRED, "ssl_check_hostname": True}
    if options:
        files = options[REDIS_CA_OPTION]
        if len(files) != 1 or not files[0]:
            raise ImproperlyConfigured(f"{variable} must name one file in {REDIS_CA_OPTION}")
        use_ssl[REDIS_CA_OPTION] = files[0]
    return parts._replace(query="", fragment="").geturl(), use_ssl


# Kombu waits for ever by default. A broker that stops answering without closing the connection
# would then hang beat, and no job would run again. Now beat logs an error and goes on to the next one due. Far above
# the second for which a waiting worker's own read blocks.
BROKER_TIMEOUTS = {"socket_connect_timeout": 5, "socket_timeout": 10, "socket_keepalive": True}
CELERY_PREFIX = "CELERY_"


def refuse_celery_variables(environment: Mapping[str, str]) -> None:
    """Refuses every CELERY_ variable. Celery puts several of them before its own settings.

    CELERY_BROKER_URL, for one, would go around the check on JOBS_BROKER_URL. Celery's command line
    turns its --broker option, and a plain BROKER_URL, into that variable before it loads the app.
    """
    names = sorted(name for name in environment if name.startswith(CELERY_PREFIX))
    if names:
        raise ImproperlyConfigured(f"{', '.join(names)} must not be set, by itself, by the same name without "
                                   "CELERY_ or by an option: the jobs take their broker from JOBS_BROKER_URL only")


def celery_settings(url: str, use_ssl: dict[str, Any] | None) -> dict[str, Any]:
    """What the workers' app and beat's app have in common. Takes what check_broker returned."""
    return {
        "broker_url": url,
        "broker_use_ssl": use_ssl,
        "broker_transport_options": dict(BROKER_TIMEOUTS),
        "broker_connection_retry_on_startup": True,
        "task_serializer": "json",
        "accept_content": ["json"],
        "result_backend": None,
        "task_ignore_result": True,
        "timezone": "UTC",
        "enable_utc": True,
    }
