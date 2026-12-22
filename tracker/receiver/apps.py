from django.apps import AppConfig


class ReceiverConfig(AppConfig):
    name = "receiver"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        """Builds the contract, limiter and key cache once, before any request, so that threads
        never race to build them. Nothing here connects to Redis or the database."""
        from receiver import services

        services.get_contract()
        services.get_limiter()
        services.get_key_cache()
