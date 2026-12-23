from django.apps import AppConfig


class OperationsConfig(AppConfig):
    name = "fleet.operations"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from base.configuration import services as configuration
        from fleet.operations.retention import check_days

        configuration.register_check("fleet.operation_retention_days", check_days)
