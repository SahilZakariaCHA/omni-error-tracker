"""The ingest URL, read from protocol.json. Include this module to serve the receiver anywhere."""

from django.urls import path

from receiver import services, views

urlpatterns = [path(services.get_contract().protocol["endpoint"].removeprefix("/"), views.receive,
                    name="receiver-events")]
