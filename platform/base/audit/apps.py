from typing import Any

from django.apps import AppConfig
from django.db import connections
from django.db.models.signals import post_delete, post_migrate, post_save


def grant_prune_role(using: str, **kwargs: Any) -> None:
    """`shiso_prune` gets what has a keep rule, after every migrate (decision 0182 point 3)."""
    with connections[using].cursor() as cursor:
        cursor.execute("SELECT to_regprocedure('shiso_prune_grants()') IS NOT NULL")
        if cursor.fetchone()[0]:
            cursor.execute("SELECT shiso_prune_grants()")


class AuditConfig(AppConfig):
    name = "base.audit"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from base.audit.models import AuditEventType
        from base.audit.services import forget_detail_keys
        from base.configuration import services as configuration

        # The function itself: Django keeps a function made in here only until `ready` ends.
        for signal in (post_save, post_delete):
            signal.connect(
                forget_detail_keys, sender=AuditEventType, dispatch_uid=f"forget_{signal}"
            )
        configuration.register_overruled(
            "base.system_audit_retention_days", "base.audit_retention_days"
        )
        post_migrate.connect(forget_detail_keys, dispatch_uid="forget_detail_keys")
        post_migrate.connect(grant_prune_role, sender=self, dispatch_uid="grant_prune_role")
