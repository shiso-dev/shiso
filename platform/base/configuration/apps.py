from django.apps import AppConfig
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db.models.signals import post_delete, post_save


class ConfigurationConfig(AppConfig):
    name = "base.configuration"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from base.configurable import configurable_models
        from base.configuration import (
            api,  # noqa: F401  (registers the model API)
            declarations,
        )
        from base.configuration.models import Setting, SettingValue
        from base.configuration.services import remove_own_values
        from base.configuration.values import changed

        levels = [model.settings_level for model in configurable_models()]
        if len(set(levels)) != len(levels):  # their records would share values
            raise ImproperlyConfigured(f"Two models have the same settings level: {levels}")
        declarations.check_pages(settings.SHISO_MODULES)
        for signal in (post_save, post_delete):
            for model in (Setting, SettingValue):
                uid = f"forget_{model.__name__}_{signal}"
                signal.connect(changed, sender=model, dispatch_uid=uid)
        # One sender each: a receiver for every model would slow every delete down.
        for model in configurable_models():
            post_delete.connect(remove_own_values, sender=model, dispatch_uid="remove_own_values")
