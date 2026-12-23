"""The word, colour and icon of a value, declared on the model and drawn by one `Status`.

A model says `status_look = {"state": {"open": ("danger", "warning")}}`: the field (of the model or
of its output), the stored value or word, then tone, icon and, where the value is not a choice of
the column, the label. A module adds or changes looks in its extension of the model."""

from django.apps import apps
from django.core.exceptions import FieldDoesNotExist

Look = dict[str, str]  # {"label", "tone", "icon"}


def choice_labels(model: str, name: str) -> dict[str, str]:
    """The labels of a choices field, as the model declares them (as in Odoo)."""
    try:
        field = apps.get_model(model)._meta.get_field(name)
    except FieldDoesNotExist:  # an annotation of the list: no choices
        return {}
    return {str(value): str(label) for value, label in getattr(field, "flatchoices", ())}


def looks_of(model: str, name: str) -> dict[str, Look]:
    declared: dict[str, tuple[str, ...]] = {}
    # The model's own classes first, then its extensions in module order, so the last one wins.
    classes = reversed(apps.get_model(model).__mro__)
    for cls in sorted(classes, key=lambda c: "_inherit" in c.__dict__):
        declared.update(cls.__dict__.get("status_look", {}).get(name, {}))
    labels = choice_labels(model, name)
    return {
        value: {
            "label": label[0] if label else labels.get(value, value),
            "tone": tone,
            "icon": icon,
        }
        for value, (tone, icon, *label) in declared.items()
    }


def look(model: str, name: str, value: str) -> Look:
    """The look of one value; a value without one reads as itself, grey."""
    return looks_of(model, name).get(value, {"label": value, "tone": "neutral", "icon": "unknown"})
