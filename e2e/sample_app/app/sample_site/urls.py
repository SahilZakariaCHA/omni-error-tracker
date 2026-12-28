"""The URL patterns the contract's cases name, and pages that log, queue tasks and fail in a named way."""

from django.urls import path
from records import views

urlpatterns = [
    path("invoices/<int:id>/", views.invoice),
    path("patients/", views.patients),
    path("patients/new/", views.new_patient),
    path("patients/<str:name>/", views.patient),
    path("imports/", views.import_file),
    path("imports/nightly/", views.nightly_import),
    path("tasks/", views.queue_task),
    path("tasks/<str:name>/", views.queue_failing_task),
    path("plant/<str:service>/", views.plant),
    path("faults/<str:kind>/", views.fault),
]
