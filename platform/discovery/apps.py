from django.apps import AppConfig


class DiscoveryConfig(AppConfig):
    name = "discovery"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from dataclasses import replace

        from base.accounts import permission_files
        from discovery import permission_keys, read_api  # noqa: F401  (registers the model API)
        from discovery.scans import scan_steps
        from fleet.operations.actions import ACTIONS, register

        register("host.discover", replace(ACTIONS["host.discover"], steps=scan_steps))

        permission_files.require(*(v for k, v in vars(permission_keys).items() if k.isupper()))
