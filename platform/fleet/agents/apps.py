from django.apps import AppConfig


class AgentsConfig(AppConfig):
    name = "fleet.agents"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from base.accounts import permission_files
        from fleet import permission_keys

        permission_files.require(
            *(v for k, v in vars(permission_keys).items() if k.isupper() and isinstance(v, str))
        )
