from collections.abc import Iterator
from pathlib import Path

import django
import pytest
from django.conf import settings
from mock_receiver import MockReceiver, make_certificate

settings.configure(
    DEBUG=False,
    SECRET_KEY="fake-secret-for-tests",
    ALLOWED_HOSTS=["testserver"],
    ROOT_URLCONF="django_site",
    INSTALLED_APPS=["omni_error_catcher"],
    MIDDLEWARE=["omni_error_catcher.middleware.route_middleware", "django_site.case_middleware"],
)
django.setup()


@pytest.fixture(scope="session")
def certificate(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    return make_certificate(tmp_path_factory.mktemp("tls"))


@pytest.fixture
def receiver(
    certificate: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> Iterator[MockReceiver]:
    """A local HTTPS receiver whose certificate this process trusts."""
    monkeypatch.setenv("SSL_CERT_FILE", str(certificate[0]))
    with MockReceiver(certificate) as running:
        yield running
