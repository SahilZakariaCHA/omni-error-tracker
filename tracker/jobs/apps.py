from django.apps import AppConfig


class JobsConfig(AppConfig):
    """The background jobs (step 6). They read and write the other apps' tables, and have none of their own."""

    name = "jobs"
