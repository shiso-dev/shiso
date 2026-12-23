from django.apps import AppConfig


class MonitoringConfig(AppConfig):
    name = "monitoring"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from base.accounts import permission_files
        from base.configuration import services as configuration
        from monitoring import (  # noqa: F401  (register the model APIs)
            alert_api,
            channels,
            delivery,
            heartbeat,
            incident_api,
            permission_keys,
            settings_api,
        )

        channels.load()
        configuration.register_check(
            "monitoring.delivery_retry_minutes", delivery.check_retry_minutes
        )
        configuration.register_check("monitoring.heartbeat_channel", heartbeat.check_channel)
        permission_files.require(*(v for k, v in vars(permission_keys).items() if k.isupper()))
