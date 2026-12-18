from django.apps import AppConfig
from django.db.models.signals import post_delete, post_save


class ConfigurationConfig(AppConfig):
    name = "base.configuration"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from base.configuration import api  # noqa: F401  (registers the model API)
        from base.configuration.models import Setting
        from base.configuration.values import forget

        for signal in (post_save, post_delete):
            signal.connect(forget, sender=Setting, dispatch_uid=f"forget_settings_{signal}")
