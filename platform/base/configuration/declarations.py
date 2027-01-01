"""The settings the data files declare, known before there is a database: the API and the forms need
their names and types at start."""

from collections import Counter
from collections.abc import Sequence
from functools import cache
from typing import Any

from django.core.exceptions import ImproperlyConfigured

from base.configurable import configurable_models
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


def pages(registry: xml_views.Registry) -> tuple[tuple[str, str], ...]:
    """The section and the name of every page of Settings, in the order of the menu: a client
    action that a menu entry opens says its section in its context. An action without an entry is
    a page nobody reaches."""
    menus = xml_views.merged_menus(registry).values()
    found = []
    for menu in sorted(menus, key=xml_views.menu_sequence):
        key = xml_views.menu_ref(menu, "action")
        record = registry.records.get(key) if key and xml_views.menu_active(menu) else None
        if record is None or record.model != "ir.actions.client":
            continue
        context = xml_views.literal(record.el, record.text("context", "{}"), dict)
        if "section" in context:
            found.append((context["section"], menu.attrs.get("name", "")))
    return tuple(found)


def _check_record_forms(registry: xml_views.Registry, settings: dict[str, Setting]) -> None:
    """A record that can hold own values has them on its form, in one place."""
    models = {model._meta.label: model for model in configurable_models()}
    for key, arch in xml_views.inherited(registry).items():
        model = models.get(registry.records[key].text("model"))
        if model is None or arch.tag != "form":
            continue
        held = [s.key for s in settings.values() if model.settings_level in s.levels and s.section]
        tags = len(arch.findall(".//settings"))
        if held and tags != 1:
            raise ImproperlyConfigured(
                f"The form of {model._meta.label_lower} has {tags} <settings/> tags; it needs "
                f"exactly one, or nobody can give it an own value of {held[0]}."
            )


def check_pages(modules: Sequence[Any]) -> None:
    """Each section that settings name has exactly one page, or SHISO does not start: a setting
    without one could be changed by nobody. A page cannot show values by environment type yet.
    A record form with own values has one place for them."""
    registry = xml_views.Registry(modules)
    on_pages = Counter(section for section, _ in pages(registry))
    settings = declared(modules)
    for module, el, _ in data_files.every_record(modules):
        if el.get("model", "").lower() != Setting._meta.label_lower:
            continue
        key = data_files.field_values(el, Setting).get("key", "")
        section = settings[key].section
        if not section:
            continue
        named = f"Module {module.name}: the setting {key} is in the section {section!r}"
        if on_pages[section] != 1:
            raise ImproperlyConfigured(
                f"{named}, which has {on_pages[section]} pages in Settings; it needs exactly one."
            )
        if settings[key].environment_types:
            raise ImproperlyConfigured(
                f"{named} and has a value by environment type, which its page cannot show yet."
            )
    _check_record_forms(registry, settings)
