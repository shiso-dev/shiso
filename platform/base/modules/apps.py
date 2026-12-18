from typing import Any

from django.apps import AppConfig
from django.db.models.signals import post_migrate


def sync_after_migrate(using: str = "default", **kwargs: Any) -> None:
    """Module rows follow the modules found, right after `migrate`, as data files do."""
    from django.conf import settings
    from django.db import connections

    from base.modules import sync

    if "modules_module" in connections[using].introspection.table_names():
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
