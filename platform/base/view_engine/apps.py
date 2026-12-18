from typing import Any

from django.apps import AppConfig, apps
from django.db import connections
from django.db.models.signals import post_migrate


def load_data_files(using: str = "default", **kwargs: Any) -> None:
    """Seed data goes in right after `migrate`, as the schema owner; never at app start."""
    from base.view_engine import data_files

    if "accounts_externalid" in connections[using].introspection.table_names():
        data_files.load_data(using=using)  # a partial migrate may not have the table yet


class ViewEngineConfig(AppConfig):
    name = "base.view_engine"

    def ready(self) -> None:
        from django.conf import settings

        from base import inheritance
        from base.view_engine import access, checks, saved_filters  # noqa: F401

        inheritance.load(settings.SHISO_MODULES)  # before anything reads a model or its API

        access.load()  # a broken access or scope file stops start, naming path:line
        # `view_engine` has no models, so Django does not send the signal for it: use `accounts`.
        post_migrate.connect(
            load_data_files, sender=apps.get_app_config("accounts"), dispatch_uid="load_data_files"
        )
