"""The jobs' broker (Celery's Redis): one checked URL, and TLS that is always verified.

It loads no Django settings, so beat, which runs without them, uses the same check.
"""

import ssl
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
