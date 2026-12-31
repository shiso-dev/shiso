"""What an audit entry's target is called for the person reading it. The target's own view
decides what they may see (access rows, record rules, archived records), and its list serializer
gives the name, so this module knows no model."""

from collections import defaultdict
from collections.abc import Callable, Iterable
from typing import Any

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.http import HttpRequest
from django.utils.text import capfirst
from rest_framework.request import Request

from base.accounts.models import User
from base.audit.models import AuditEvent
from base.view_engine.filters import keys_named
from base.view_engine.registry import declarations


def target_model(target_type: str) -> type[models.Model] | None:
    """The model a stored target type names; None for any other word ("list", "endpoint")."""
    if "." not in target_type:
        return None
    try:
        return apps.get_model(target_type)
    except LookupError:  # its module is gone
        return None


def type_label(target_type: str) -> str:
    """The word its own page uses ("Server"), else the model's name."""
    model = target_model(target_type)
    if model is None:
        return target_type
    declaration = declarations().get(f"{model._meta.app_label}.{model.__name__}")
    return declaration.form.label if declaration else capfirst(str(model._meta.verbose_name))


def type_words(lookup: str) -> Callable[[Request, str], Q]:
    """Search a column of stored target types by the word `type_label` shows for them."""

    def holds(request: Request, word: str) -> Q:
        labels = {m._meta.label: type_label(m._meta.label) for m in apps.get_models()}
        found = keys_named(word, labels)
        return Q(**{f"{lookup}__in": [*found, *(label.lower() for label in found)]})

    return holds


def describe(
    events: Iterable[AuditEvent], request: Request
) -> dict[tuple[str, str], dict[str, str]]:
    """`(target_type, target_id)` to the name and link of every target this person may open, with
    the `context` its page shows beside the title (the project of an environment). One
    lookup for each type, whatever the number of rows. Anything else is left out."""
    wanted: defaultdict[str, set[str]] = defaultdict(set)
    for event in events:
        if event.target_id:
            wanted[event.target_type].add(event.target_id)
    found: dict[tuple[str, str], dict[str, str]] = {}
    for target_type, ids in wanted.items():
        for target_id, entry in _of_type(target_type, ids, request).items():
            found[target_type, target_id] = entry
    return found


def describe_to(
    events: Iterable[AuditEvent], person: User
) -> dict[tuple[str, str], dict[str, str]]:
    """`describe` where there is no request, as in a worker: as this person's own GET would."""
    http = HttpRequest()
    http.method = "GET"
    request = Request(http)
    request.user = person
    return describe(events, request)


def _keys(model: type[models.Model], ids: set[str]) -> dict[Any, str]:
    keys: dict[Any, str] = {}
    for target_id in ids:
        try:
            keys[model._meta.pk.to_python(target_id)] = target_id
        except ValidationError:  # not a key of this model
            continue
    return keys


def _of_type(target_type: str, ids: set[str], request: Request) -> dict[str, dict[str, str]]:
    model = target_model(target_type)
    if model is None:
        return {}
    declaration = declarations().get(f"{model._meta.app_label}.{model.__name__}")
    if declaration is None:  # no page, so no name a person could have read there
        return {}
    view: Any = declaration.view(request=request, kwargs={}, action="retrieve", detail=True)
    view.format_kwarg = None
    api = view.api
    if api.read and api.read(view.authority, None):
        return {}
    keys = _keys(model, ids)
    rows = list(view.scoped_queryset(view.authority).filter(pk__in=keys))
    found = {}
    form = declaration.form
    contexts = dict(_names(view, rows, form.title_context)) if form.title_context else {}
    for pk, name in _names(view, rows, form.title):
        link = {} if api.list_only else {"href": f"{declaration.route}/{pk}"}
        context = {"context": contexts[pk]} if pk in contexts else {}
        found[keys[pk]] = {"name": name, **context, **link}
    return found


def _names(view: Any, rows: list[Any], title: str) -> Iterable[tuple[Any, str]]:
    """Only the title (or its context) of each row, as the list would show it: serializing whole
    rows would ask for everything else they show, row by row."""
    listing = view.api.list_serializer(rows, many=True, context=view.get_serializer_context())
    # The child knows its list, so a name that needs a lookup (an operation's) makes one.
    field = listing.child.fields.get(title)
    visible = getattr(listing.child, "visible_fields", None)
    if field is None or (visible and title not in visible()):
        return
    for row in rows:
        if (value := field.get_attribute(row)) is not None:
            if name := field.to_representation(value):
                yield row.pk, str(name)
