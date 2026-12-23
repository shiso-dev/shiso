"""The names mail gives its choices in the OpenAPI file (see `base/api_names.py`)."""


def entry_kinds() -> list[tuple[str, str]]:
    from mail.models import Message

    return Message.Kind.choices


# Without it the name would be `MessageKindEnum`, which the delivery log's `message_kind` has.
ENUM_NAMES = {"ChatterEntryKindEnum": "mail.api_names.entry_kinds"}
