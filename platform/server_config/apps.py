from django.apps import AppConfig


class ServerConfigConfig(AppConfig):
    name = "server_config"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from fleet.operations.actions import register
        from server_config.setup import ACTIONS

        for key, action in ACTIONS.items():
            register(key, action)
