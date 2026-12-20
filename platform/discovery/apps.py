from django.apps import AppConfig


class DiscoveryConfig(AppConfig):
    name = "discovery"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from base.accounts import permission_files
        from discovery import permission_keys, read_api  # noqa: F401  (registers the model API)

        permission_files.require(*(v for k, v in vars(permission_keys).items() if k.isupper()))
