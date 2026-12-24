"""Seed data from XML data files, with external IDs (decision 0161, points 11 to 13).

`<record id model>` with `<field>` children (text, `ref` or a plain-literal `eval`) creates or
updates one row and keeps its external ID (`module.id`) in `ExternalId`. On a database that has
the row already, the first load attaches the external ID by the model's `natural_key_fields`
(or a row its `also_same` names)
and creates nothing twice. A record in `<data noupdate="1">` is created once and then left
alone; any other is brought up to the file at every load, but only in the fields the file names.
A `ref` to an id that does not exist stops the load, naming `module/path.xml:line`.

The load runs right after `migrate` (`post_migrate`, see `apps.py`), as the schema owner, never
when the app starts.
"""

import ast
from collections.abc import Callable, Iterator, Sequence
from functools import partial
from typing import Any

from django.apps import apps
from django.conf import settings
from django.core.exceptions import FieldDoesNotExist, ValidationError
from django.db import transaction
from django.db.models import Q
from lxml import etree

from base.accounts import permission_files
from base.tracking import track
from base.view_engine import access, xml_views

ELSEWHERE = (*xml_views.MODELS, access.RULE_MODEL, *permission_files.MODELS)  # read elsewhere


def walk(parent: etree._Element, noupdate: bool = False) -> Iterator[tuple[etree._Element, bool]]:
    for el in parent:
        if el.tag == "data":
            if set(el.attrib) - {"noupdate", xml_views.SRC}:
                raise xml_views.fail(el, "<data> only takes noupdate")
            yield from walk(el, el.get("noupdate") == "1")
        elif el.tag == "record":
            if el.get("model") not in ELSEWHERE:
                yield el, el.get("noupdate", "1" if noupdate else "0") == "1"
        elif el.tag != "menuitem":
            raise xml_views.fail(el, f"unknown tag <{el.tag}> (expected record, menuitem or data)")


def every_record(
    modules: Sequence[Any] | None = None,
) -> Iterator[tuple[Any, etree._Element, bool]]:
    """Every module's data records in dependency order: the module, the record, its noupdate."""
    for module in xml_views.fixed_order(modules if modules is not None else settings.SHISO_MODULES):
        for rel, path in xml_views.data_files(module):
            for el, noupdate in walk(xml_views.parsed(module, rel, path)):
                yield module, el, noupdate


def field_values(
    el: etree._Element,
    model: Any,
    reference: Callable[[etree._Element, Any], Any] | None = None,
) -> dict[str, Any]:
    """The values a record names, by column, checked by their fields; `reference` finds the row a
    `ref` means."""
    values: dict[str, Any] = {}
    for child in el:
        name = child.get("name", "")
        try:
            field = model._meta.get_field(name)
        except FieldDoesNotExist:
            field = None
        if child.tag != "field" or field is None or not field.concrete or field.primary_key:
            raise xml_views.fail(child, f"unknown field {name!r} on {el.get('model')}")
        if field.attname in values:
            raise xml_views.fail(child, f"field {name!r} is given twice")
        if "ref" in child.attrib and reference:
            values[field.attname] = reference(child, field)
        elif field.is_relation:
            raise xml_views.fail(child, f"field {name!r} takes a ref")
        else:
            values[field.attname] = _plain_value(child, field)
    return values


def _plain_value(child: etree._Element, field: Any) -> Any:
    raw: Any = (child.text or "").strip()
    if "eval" in child.attrib:
        try:
            raw = ast.literal_eval(child.get("eval", ""))
        except (ValueError, SyntaxError):
            raise xml_views.fail(child, "eval takes a plain literal only") from None
    try:
        return field.clean(raw, None)
    except ValidationError as exc:
        raise xml_views.fail(child, f"{field.name}: {'; '.join(exc.messages)}") from None


def same_row(model: Any, values: dict[str, Any], manager: Any) -> Any:
    """The row there already: by the model's natural keys, or one its `also_same` names."""
    names = [model._meta.get_field(k).attname for k in getattr(model, "natural_key_fields", ())]
    if not names or not all(name in values for name in names):
        return None
    same = Q(**{name: values[name] for name in names})
    if also := getattr(model, "also_same", None):
        same |= also(values)
    return manager.filter(same).first()


class Loader:
    def __init__(self, using: str):
        from base.accounts.models import ExternalId

        self.using = using
        self.ids = {(e.module, e.name): e for e in ExternalId.objects.using(using).all()}

    def reference(self, module: str, child: etree._Element, field: Any) -> Any:
        ref = child.get("ref", "")
        key = tuple(ref.split(".", 1)) if "." in ref else (module, ref)
        found = self.ids.get(key)
        if found is None:
            raise xml_views.fail(child, f"ref={ref!r} is not an external id")
        if found.model != access.canonical(field.related_model._meta.label):
            raise xml_views.fail(child, f"ref={ref!r} is a {found.model}, not a {field.name}")
        return field.related_model._meta.pk.to_python(found.res_id)

    def apply(self, module: str, el: etree._Element, noupdate: bool) -> None:
        from base.accounts.models import ExternalId

        unknown = set(el.attrib) - {"id", "model", "noupdate", xml_views.SRC}
        rid = el.get("id", "")
        if unknown or not rid or "." in rid:
            raise xml_views.fail(el, "a record needs a plain id and a model; nothing else")
        try:
            model = apps.get_model(el.get("model", ""))
        except (LookupError, ValueError):
            raise xml_views.fail(el, f"unknown model {el.get('model')!r}") from None
        label = access.canonical(el.get("model", ""))
        values = field_values(el, model, partial(self.reference, module))
        if problem := getattr(model, "declaration_error", lambda v: None)(values):
            raise xml_views.fail(el, f"{rid}: {problem}")  # a model may check its own records
        manager = model._default_manager.using(self.using)
        ext = self.ids.get((module, rid))
        if ext is not None and ext.model != label:
            raise xml_views.fail(el, f"id {rid!r} already names a {ext.model}")
        found = manager.filter(pk=ext.res_id).first() if ext else None
        attached = False
        if found is None:
            found = same_row(model, values, manager)
            attached = found is not None
        if found is None:
            found = model(**values)
            found.save(using=self.using)
            track(found, None)  # a data file is loaded by the system
        elif not (noupdate and (attached or ext is not None)):
            for name, value in values.items():
                setattr(found, name, value)
            # Only what the file names: a value somebody saves at this moment is not put back.
            found.save(using=self.using, update_fields=list(values))
            track(found, None)
        if ext is None:
            ext = ExternalId(module=module, name=rid)
        ext.model, ext.res_id, ext.noupdate = label, str(found.pk), noupdate
        ext.save(using=self.using)
        self.ids[(module, rid)] = ext


def load_data(modules: Sequence[Any] | None = None, using: str = "default") -> None:
    """Every module's data files in dependency order; one transaction, a bad file loads none."""
    loader = Loader(using)
    with transaction.atomic(using=using):
        for module, el, noupdate in every_record(modules):
            loader.apply(module.name, el, noupdate)
