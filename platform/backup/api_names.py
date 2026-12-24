"""The names backup gives its choices in the OpenAPI file (see `base/api_names.py`)."""


def states() -> list[tuple[str, str]]:
    from backup.models import Backup

    return Backup.State.choices


def types() -> list[tuple[str, str]]:
    from backup.models import Backup

    return Backup.Type.choices


ENUM_NAMES = {
    "BackupStateEnum": "backup.api_names.states",
    "BackupTypeEnum": "backup.api_names.types",
}
