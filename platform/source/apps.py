from django.apps import AppConfig


class SourceConfig(AppConfig):
    name = "source"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from base.accounts import permission_files
        from fleet.operations.actions import register
        from source import api, operations, permission_keys  # noqa: F401  (registers the model API)

        permission_files.require(permission_keys.MANAGE_SOURCE)
        register(operations.VERIFY, operations.ACTION)
