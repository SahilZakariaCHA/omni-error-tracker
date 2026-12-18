import logging

from django.apps import AppConfig


class OmniErrorCatcherConfig(AppConfig):
    name = "omni_error_catcher"
    verbose_name = "Omni error catcher"

    def ready(self) -> None:
        try:
            from django.conf import settings

            from .startup import start

            start(settings)
        except Exception:  # noqa: BLE001 - a broken catcher must never stop the app booting
            logging.getLogger("omni_error_catcher").warning(
                "Omni error catcher is off: it could not start."
            )
