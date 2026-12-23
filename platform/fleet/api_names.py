"""The names fleet gives its choices in the OpenAPI file (see `base/api_names.py`)."""


def operation_states() -> list[tuple[str, str]]:
    from fleet.operations.models import Operation

    return Operation.State.choices


def operation_statuses() -> list[str]:
    from fleet.operations.read_api import STATUS_WORDS

    return list(dict.fromkeys(STATUS_WORDS.values()))


ENUM_NAMES = {
    "OperationStateEnum": "fleet.api_names.operation_states",
    "OperationStatusEnum": "fleet.api_names.operation_statuses",
}
