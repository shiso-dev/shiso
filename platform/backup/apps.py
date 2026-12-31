from django.apps import AppConfig


class BackupConfig(AppConfig):
    name = "backup"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from django.db.models.signals import post_delete

        from backup import actions, api, operations, permission_keys, send, setup_part, stores  # noqa: F401
        from backup.models import Repository
        from base.accounts import permission_files
        from base.backup_storage import keys
        from fleet.operations.actions import register
        from server_config.setup import register_part

        permission_files.require(permission_keys.TRIGGER_BACKUP)
        register(actions.TAKE, actions.ACTION)
        register_part("backup", setup_part.PART)
        register(operations.TEST, operations.ACTION)
        register(send.SEND, send.ACTION)
        keys.register_need(stores.needed_keys)
        post_delete.connect(stores.forget_password, Repository, dispatch_uid="backup_store_gone")
