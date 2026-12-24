from django.apps import AppConfig


class SourceConfig(AppConfig):
    name = "source"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from base.accounts import permission_files
        from fleet.operations.actions import register
        from source import (  # noqa: F401  (registers the model APIs)
            api,
            branch_api,
            operations,
            permission_keys,
        )

        permission_files.require(permission_keys.MANAGE_SOURCE)
        register(operations.VERIFY, operations.ACTION)
        register(operations.FETCH, operations.FETCH_ACTION)
