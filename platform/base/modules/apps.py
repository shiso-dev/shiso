from typing import Any

from django.apps import AppConfig
from django.db.models.signals import post_migrate


def sync_after_migrate(using: str = "default", **kwargs: Any) -> None:
    """Module rows follow the modules found, right after `migrate`, as data files do."""
    from django.conf import settings
    from django.db import connections

    from base.modules import sync
    from base.modules.models import Module

    connection = connections[using]
    table = Module._meta.db_table
    if table not in connection.introspection.table_names():
        return
    with connection.cursor() as cursor:
        there = {c.name for c in connection.introspection.get_table_description(cursor, table)}
    # after a step back a column may be gone; the way forward ends here again
    if there >= {field.column for field in Module._meta.local_concrete_fields}:
        sync.sync_modules(
            settings.SHISO_FOUND_MODULES,
            settings.BASE_DIR,
            using=using,
            loaded=settings.SHISO_MODULES,
        )


class ModulesConfig(AppConfig):
    name = "base.modules"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        post_migrate.connect(sync_after_migrate, sender=self, dispatch_uid="sync_modules")
