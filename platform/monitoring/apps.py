from django.apps import AppConfig


class MonitoringConfig(AppConfig):
    name = "monitoring"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from base.accounts import permission_files
        from monitoring import alert_api, incident_api, permission_keys  # noqa: F401  (register the model APIs)

        permission_files.require(*(v for k, v in vars(permission_keys).items() if k.isupper()))
