from django.apps import AppConfig


class BackupStorageConfig(AppConfig):
    name = "base.backup_storage"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from base.backup_storage import api, kinds, s3  # noqa: F401  (the API and SHISO's kinds)
