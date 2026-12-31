"""The settings the data files declare, known before there is a database: the API and the forms need
their names and types at start."""

from collections import Counter
from collections.abc import Sequence
from functools import cache
from typing import Any

from django.core.exceptions import ImproperlyConfigured

from base.configuration.models import Setting
from base.view_engine import data_files, xml_views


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


def _pages(modules: Sequence[Any]) -> list[str]:
    """The section of every page of Settings: a client action that a menu entry opens says it in
    its context. An action without an entry is a page nobody reaches."""
    registry = xml_views.Registry(modules)
    opened = {
        xml_views.menu_ref(menu, "action")
        for menu in xml_views.merged_menus(registry).values()
        if xml_views.menu_active(menu)
    }
    contexts = (
        xml_views.literal(record.el, record.text("context", "{}"), dict)
        for key, record in registry.records.items()
        if record.model == "ir.actions.client" and key in opened
    )
    return [context["section"] for context in contexts if "section" in context]


def check_pages(modules: Sequence[Any]) -> None:
    """Each section that settings name has exactly one page, or SHISO does not start: a setting
    without one could be changed by nobody. A page cannot show values by environment type yet."""
    pages = Counter(_pages(modules))
    settings = declared(modules)
    for module, el, _ in data_files.every_record(modules):
        if el.get("model", "").lower() != Setting._meta.label_lower:
            continue
        key = data_files.field_values(el, Setting).get("key", "")
        section = settings[key].section
        if not section:
            continue
        named = f"Module {module.name}: the setting {key} is in the section {section!r}"
        if pages[section] != 1:
            raise ImproperlyConfigured(
                f"{named}, which has {pages[section]} pages in Settings; it needs exactly one."
            )
        if settings[key].environment_types:
            raise ImproperlyConfigured(
                f"{named} and has a value by environment type, which its page cannot show yet."
            )
