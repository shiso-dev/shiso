"""Tracked values in words, for one reader: labels for fields and choices, a linked record's name
only when the reader can open it. Never a raw value the record's own API would hide."""

from collections.abc import Iterable, Sequence
from typing import Any

from django.apps import apps
from django.core.exceptions import FieldDoesNotExist

from base.accounts.models import User
from base.view_engine.declarations import Field, walk
from base.view_engine.registry import declarations
from mail import access
from mail.models import TrackingValue
from mail.thread import is_sent, sent_by

HIDDEN = "a record you cannot see"
DELETED = "deleted"


class Renderer:
    """Renders the tracked values of one page of one model's chatter for `request.user`."""

    def __init__(self, api: Any, request: Any, values: Iterable[TrackingValue]):
        self.model = apps.get_model(api.model)
        form = declarations()[api.model].form
        self.labels = {n.field: n.label for n in walk(form) if isinstance(n, Field) and n.label}
        serializer = api.detail_serializer(context={"request": request})
        visible = serializer.visible_fields()
        self.sent = sent_by(serializer, visible)
        # The fields this reader is sent under their own name, `<field>_name` among them.
        self.readable = {n for n in visible if not serializer.fields[n].write_only}
        self.hidden = set(serializer.fields) - visible
        self.names = self.linked_names(list(values), request.user)

    def field(self, name: str) -> Any | None:
        try:
            return self.model._meta.get_field(name)
        except FieldDoesNotExist:  # the module that had it changed or went away
            return None

    def linked_names(
        self, values: Sequence[TrackingValue], user: Any
    ) -> dict[tuple[str, str], str]:
        """`{(field, id): text}` of every link on the page: one lookup per linked model."""
        wanted: dict[str, set[str]] = {}
        for value in values:
            if value.field_type == "link":
                ids = {str(v) for v in (value.old, value.new) if v is not None}
                wanted.setdefault(value.field, set()).update(ids)
        found = {}
        for name, ids in wanted.items():
            field = self.field(name)
            target = field.related_model if field is not None else None
            if target is None:
                found.update({(name, pk): DELETED for pk in ids})
                continue
            stored = target._base_manager.filter(pk__in=ids).values_list("pk", flat=True)
            exist = {str(pk) for pk in stored}
            view = declarations().get(target._meta.label)
            seen = {}
            if view is not None:
                rows = access.readable_rows(view.view.api, user).filter(pk__in=ids)
                seen = {str(r.pk): self.name_of(r, view.form.title) for r in rows}
            if target is User:
                # Oneself, and whoever the record itself names to this reader.
                named = ids if f"{name}_name" in self.readable else ids & {str(user.pk)}
                people = User.objects.filter(pk__in=named)
                seen |= {str(p.pk): access.person_name(p) for p in people}
            for pk in ids:
                found[(name, pk)] = seen.get(pk, HIDDEN) if pk in exist else DELETED
        return found

    @staticmethod
    def name_of(record: Any, title: str) -> str:
        if isinstance(record, User):
            return access.person_name(record)
        return str(getattr(record, title, "") or f"{record._meta.verbose_name} {record.pk}")

    def text(self, value: TrackingValue, raw: Any) -> str:
        if raw is None or raw == "":
            return ""
        if value.field_type == "link":
            return self.names[(value.field, str(raw))]
        if value.field_type == "boolean":
            return "Yes" if raw else "No"
        choices = dict(getattr(self.field(value.field), "flatchoices", None) or ())
        return str(choices.get(raw, raw))

    def changes(self, values: Iterable[TrackingValue]) -> list[dict[str, str]]:
        shown = []
        for value in values:
            if value.field in self.hidden or not is_sent(value.field, self.sent):
                continue
            field = self.field(value.field)
            named = str(field.verbose_name) if field is not None else value.field.replace("_", " ")
            label = self.labels.get(value.field) or named[:1].upper() + named[1:]
            shown.append(
                {
                    "label": label,
                    "old": self.text(value, value.old),
                    "new": self.text(value, value.new),
                }
            )
        return shown
