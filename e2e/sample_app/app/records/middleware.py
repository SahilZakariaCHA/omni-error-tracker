"""Finds the request's case and sets its user, or fails before the URL is resolved."""

from collections.abc import Callable

from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest

from records import cases

THIS_FILE = "records/middleware.py"


def case_middleware(get_response: Callable[[HttpRequest], HttpResponse]) -> Callable[[HttpRequest], HttpResponse]:
    def middleware(request: HttpRequest) -> HttpResponse:
        simulate = cases.requested(request)
        request.case = simulate
        request.user = cases.user_of(simulate)
        if simulate is None:
            return get_response(request)
        if not cases.arrived_whole(request, simulate):
            return HttpResponseBadRequest("the request doesn't hold everything in its case")
        if simulate.get("source_file") == THIS_FILE:
            raise cases.error(simulate["exception"])
        return get_response(request)

    return middleware
