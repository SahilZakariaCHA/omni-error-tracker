import pytest

from omni_error_catcher.routes import clean_route


@pytest.mark.parametrize(
    ("pattern", "expected"),
    [
        ("", "/"),
        ("patients/", "/patients/"),
        ("invoices/<int:id>/", "/invoices/<id>/"),
        ("invoices/<id>/", "/invoices/<id>/"),
        ("a/<my_conv:a>/<uuid:b>", "/a/<a>/<b>"),
        (r"^reports/(?P<year>[0-9]{4})/([a-z]+)/$", "/reports/<year>/<var>/"),
        (r"api/users/(?P<pk>[^/.]+)/$", "/api/users/<pk>/"),
        (r"^users\.(?P<format>[a-z0-9]+)/?$", "/users.<format>/"),
        (r"^files/(?P<name>(a|b)[)(]+\))/\Z", "/files/<name>/"),
        (r"^a/(?P<x>[\]]+)/(?P<y>[\w)-]+)/(?P<z>[])]+)/$", "/a/<x>/<y>/<z>/"),
        (r"^/leading/$", "/leading/"),
        ("robots.txt", "/robots.txt"),
        # Anything less simple becomes null.
        (None, None),
        (r"^a/(?:b|c)/$", None),
        (r"^a/(?=b)b/$", None),
        (r"^a/\d+/$", None),
        (r"^a/[0-9]+/$", None),
        (r"^a/.*$", None),
        (r"^a|b$", None),
        (r"^a/(?P<id>[0-9]+", None),
        (r"^a/(?P<id>[0-9]+)?/$", None),
        ("a b/", None),
        ("a/<int:id/", None),
        # Formats the contract refuses, and shapes the scrubber removes.
        ("edi/837/", None),
        ("a" * 400, None),
        ("people/jane@example.com/", None),
        ("x-000-12-3456/", None),
        ("a12345678/", None),
    ],
)
def test_route(pattern: str | None, expected: str | None) -> None:
    assert clean_route(pattern) == expected
