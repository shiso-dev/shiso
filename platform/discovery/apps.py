from django.apps import AppConfig


class DiscoveryConfig(AppConfig):
    name = "discovery"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from base.accounts import permission_files

        # read_api registers the model API
        from discovery import actions, permission_keys, read_api  # noqa: F401

        permission_files.require(permission_keys.ADOPT_INVENTORY)
        actions.register()
