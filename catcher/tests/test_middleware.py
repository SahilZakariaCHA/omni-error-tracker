"""The route middleware, on its own, in sync and async chains."""

import asyncio
import gc
import weakref
from types import SimpleNamespace

from asgiref.sync import iscoroutinefunction
from omni_error_catcher.middleware import current_route, route_middleware


class Request:
    """Stands in for HttpRequest, which accepts weak references."""

    def __init__(self, resolver_match: object) -> None:
        self.resolver_match = resolver_match


def request(route: object) -> Request:
    return Request(SimpleNamespace(route=route) if route else None)


def test_sync_chain() -> None:
    seen = []
    middleware = route_middleware(lambda _r: seen.append(current_route()) or "response")
    sample = request("invoices/<int:id>/")
    assert middleware(sample) == "response"
    assert seen == ["invoices/<int:id>/"]
    assert current_route() is None


def test_async_chain() -> None:
    seen = []

    async def view(_request: object) -> str:
        seen.append(current_route())
        return "response"

    middleware = route_middleware(view)
    assert iscoroutinefunction(middleware)
    assert asyncio.run(middleware(request("patients/"))) == "response"
    assert seen == ["patients/"]
    assert current_route() is None


def test_route_is_reset_when_the_view_raises() -> None:
    def view(_request: object) -> None:
        raise ValueError

    middleware = route_middleware(view)
    try:
        middleware(request("patients/"))
    except ValueError:
        pass
    assert current_route() is None


def test_unresolved_and_odd_routes_are_none() -> None:
    seen = []
    middleware = route_middleware(lambda _r: seen.append(current_route()))
    middleware(request(None))
    middleware(request(42))
    assert seen == [None, None]


def test_request_without_weak_references_still_works() -> None:
    seen = []
    middleware = route_middleware(lambda _r: seen.append(current_route()) or "response")
    assert middleware(SimpleNamespace(resolver_match=SimpleNamespace(route="a/"))) == "response"
    assert seen == [None]


def test_request_is_not_kept_alive() -> None:
    middleware = route_middleware(lambda _r: None)
    sample = request("patients/")
    reference = weakref.ref(sample)
    middleware(sample)
    del sample
    gc.collect()
    assert reference() is None
