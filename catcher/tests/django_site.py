"""A minimal Django project for the catcher tests. Each test says what the next request does."""

import logging
from collections.abc import Callable
from types import SimpleNamespace

from django.http import HttpRequest, HttpResponse
from django.urls import path, re_path

logger = logging.getLogger("records")
behaviour: dict[str, Callable[[], object] | None] = {"view": None, "middleware": None}


def view(_request: HttpRequest, **_kwargs: object) -> HttpResponse:
    action = behaviour["view"]
    if action is not None:
        action()
    return HttpResponse("ok")


async def async_view(_request: HttpRequest) -> HttpResponse:
    action = behaviour["view"]
    if action is not None:
        action()
    return HttpResponse("ok")


def fail_view(_request: HttpRequest) -> HttpResponse:
    raise ValueError("Jane Testpatient")


def log_view(_request: HttpRequest) -> HttpResponse:
    try:
        raise KeyError("Jane Testpatient")
    except KeyError:
        logger.exception("Lookup failed for %s", "Jane Testpatient")
    return HttpResponse("ok")


def case_middleware(get_response: Callable) -> Callable:
    """Runs before URL resolution, checks the host and adds a user, as real middleware would."""

    def middleware(request: HttpRequest) -> HttpResponse:
        request.get_host()  # As CommonMiddleware does, so bad hosts are refused.
        request.user = SimpleNamespace(email="jane@example.com", username="jane.testpatient")
        action = behaviour["middleware"]
        if action is not None:
            action()
        return get_response(request)

    return middleware


urlpatterns = [
    path("invoices/<int:id>/", view),
    path("patients/", view),
    path("patients/new/", view),
    path("patients/<str:name>/", view),
    path("imports/", view),
    path("async/", async_view),
    re_path(r"^reports/(?P<year>[0-9]{4})/$", view),
    path("edi/837/", view),
    path("fail/", fail_view),
    path("log/", log_view),
]
