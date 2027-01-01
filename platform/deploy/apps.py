from django.apps import AppConfig


class DeployConfig(AppConfig):
    name = "deploy"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from deploy import actions, api  # noqa: F401  (registers the model API)
        from fleet.operations.actions import register

        register(actions.CHECK, actions.ACTION)
