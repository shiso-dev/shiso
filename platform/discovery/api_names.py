"""The names discovery gives its choices in the OpenAPI file (see `base/api_names.py`)."""


def resource_kinds() -> list[tuple[str, str]]:
    from discovery.models import Resource

    return Resource.Kind.choices


def resource_states() -> list[tuple[str, str]]:
    from discovery.models import Resource

    return Resource.State.choices


ENUM_NAMES = {
    "ResourceKindEnum": "discovery.api_names.resource_kinds",
    "ResourceStateEnum": "discovery.api_names.resource_states",
    "ResourceStatusEnum": "discovery.read_serializers.RESOURCE_STATES",
}
