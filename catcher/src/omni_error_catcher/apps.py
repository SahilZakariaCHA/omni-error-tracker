from django.apps import AppConfig


class OmniErrorCatcherConfig(AppConfig):
    name = "omni_error_catcher"
    verbose_name = "Omni error catcher"

    def ready(self) -> None:
        from django.conf import settings

        from .startup import start

        start(settings)
