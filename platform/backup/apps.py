from django.apps import AppConfig


class BackupConfig(AppConfig):
    name = "backup"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from backup import actions, api, permission_keys  # noqa: F401  (registers the model API)
        from base.accounts import permission_files
        from fleet.operations.actions import register

        permission_files.require(permission_keys.TRIGGER_BACKUP)
        register(actions.TAKE, actions.ACTION)
