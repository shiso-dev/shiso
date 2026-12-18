from typing import Any

from django.apps import AppConfig
from django.db.models.signals import post_delete, post_migrate, post_save


class AuditConfig(AppConfig):
    name = "base.audit"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from base.audit.models import AuditEventType
        from base.audit.services import forget_detail_keys

        def forget(**kwargs: Any) -> None:
            forget_detail_keys()

        for signal in (post_save, post_delete):
            signal.connect(forget, sender=AuditEventType, dispatch_uid=f"forget_{signal}")
        post_migrate.connect(forget, dispatch_uid="forget_detail_keys")
