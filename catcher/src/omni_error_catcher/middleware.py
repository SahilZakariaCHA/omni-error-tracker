"""Remembers the current request, so that errors logged during it get its route."""

import contextvars
import weakref
from collections.abc import Awaitable, Callable
from typing import Any

from asgiref.sync import iscoroutinefunction
from django.utils.decorators import sync_and_async_middleware

# A weak reference, so the request is never kept alive by the catcher.
_current_request: contextvars.ContextVar[Any] = contextvars.ContextVar(
    "omni_error_catcher_request", default=None
)


def route_of(request: object) -> str | None:
    """The URL pattern the request matched. Never the requested path."""
    route = getattr(getattr(request, "resolver_match", None), "route", None)
    return route if isinstance(route, str) else None


def current_route() -> str | None:
    reference = _current_request.get()
    return route_of(reference()) if reference is not None else None


def _reference(request: object) -> "weakref.ref[Any] | None":
    try:
        return weakref.ref(request)
    except TypeError:
        # Not a Django request. Its errors are still reported, without a route.
        return None


@sync_and_async_middleware
def route_middleware(get_response: Callable[[Any], Any]) -> Callable[[Any], Any]:
    if iscoroutinefunction(get_response):

        async def async_middleware(request: Any) -> Any:
            previous = _current_request.get()
            _current_request.set(_reference(request))
            try:
                response: Awaitable[Any] = get_response(request)
                return await response
            finally:
                _current_request.set(previous)

        return async_middleware

    def middleware(request: Any) -> Any:
        previous = _current_request.get()
        _current_request.set(_reference(request))
        try:
            return get_response(request)
        finally:
            _current_request.set(previous)

    return middleware
