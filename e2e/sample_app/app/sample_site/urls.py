"""The URL patterns the contract's cases name, one page that logs and one that queues tasks."""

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
]
