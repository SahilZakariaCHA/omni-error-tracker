"""URLs for the receiver's own entry point: the one ingest URL, and fixed answers for anything else."""

from django.urls import include, path

urlpatterns = [path("", include("receiver.urls"))]

handler404 = "receiver.views.not_found"
handler500 = "receiver.views.server_error"
