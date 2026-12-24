"""The settings the data files declare, known before there is a database: the API and the forms need
their names and types at start."""

from collections.abc import Sequence
from functools import cache
from typing import Any

from base.configuration.models import Setting
from base.view_engine import data_files


def declared(modules: Sequence[Any] | None = None) -> dict[str, Setting]:
    """Every declared setting by its key, unsaved. A later module may change one, as it does when
    the files are loaded."""
    found: dict[str, dict[str, Any]] = {}
    for _, el, _ in data_files.every_record(modules):
        if el.get("model", "").lower() == Setting._meta.label_lower:
            values = data_files.field_values(el, Setting)
            found.setdefault(values.get("key", ""), {}).update(values)
    return {key: Setting(**values) for key, values in found.items()}


@cache
def installed() -> dict[str, Setting]:
    """The settings of the modules this process runs with. Read names and types only: the values
    and the limits of the moment are in the database."""
    return declared()
