"""Finds the request's case and sets its user, or fails before the URL is resolved.

A test can have the user's details taken off again, to prove that the view looks for them.

Each answer also names the process that gave it."""

import os
from collections.abc import Callable

from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest

from records import cases

THIS_FILE = "records/middleware.py"
PROCESS_HEADER = "X-Sample-Process"
WITHOUT_USER_HEADER = "X-Sample-Without-User"


def case_middleware(get_response: Callable[[HttpRequest], HttpResponse]) -> Callable[[HttpRequest], HttpResponse]:
    def middleware(request: HttpRequest) -> HttpResponse:
        simulate = cases.requested(request)
        request.case = simulate
        request.user = cases.user_of(simulate)
        if simulate is not None and not cases.arrived_whole(request, simulate):
            return HttpResponseBadRequest("the request doesn't hold everything in its case")
        if simulate is not None and simulate.get("source_file") == THIS_FILE:
            raise cases.error(simulate["exception"])
        if WITHOUT_USER_HEADER in request.headers:
            request.user = cases.user_of(None)
        response = get_response(request)
        response[PROCESS_HEADER] = str(os.getpid())
        return response

    return middleware
