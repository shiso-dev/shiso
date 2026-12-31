"""Tracked field changes, written into the chatter's own tables when the change happens.

A chatter model gets one extension that inherits `MailThread` and names its `tracked_fields`
(decision 0163). `save` compares the tracked fields with their stored values and writes one tracking
message for a create or a change, in the saving transaction (so a rollback takes it away); the
write path then calls `base.tracking.track(instance, actor)`, which names `actor` as its author.
A message nobody claims by the commit gets the system actor and one `mail.no_actor` warning, and
the test suite fails on one left open (`unclaimed`, see `platform/conftest.py`).

Limit: two concurrent saves of one row can each read the same stored value, so one message may
show a wrong old value (no row lock is taken).
"""

import logging
import sys
from collections.abc import Container
from typing import Any, ClassVar

from django.apps import apps
from django.core import checks
from django.core.exceptions import ImproperlyConfigured
from django.db import ProgrammingError, connection, models, transaction
from django.db.models.functions import Cast
from django.db.models.signals import post_delete, pre_delete

from base.accounts.models import ExternalId
from base.audit.redaction import scrub_text
from base.inheritance import Extends
from mail import access, clear_history, followers, routing
from mail.models import Follower, Message, Subtype, TrackingValue

log = logging.getLogger("mail")
CREATED = "Created"  # the body of a record's first tracking message
SECRET_WORDS = ("password", "secret", "token", "key", "private", "authorization")
SAVE_ARGS = ("force_insert", "force_update", "using", "update_fields")  # Model.save, in order


class Open:
    """The messages one save wrote, until `track_changes` names their author; a commit that finds
    them still open names the system actor. It lives in `connection.run_on_commit`, so a rollback
    (a savepoint's too) drops it with the rows."""

    def __init__(self, label: str, pk: Any, ids: list[int], where: str, adding: bool) -> None:
        self.label, self.pk, self.ids, self.where, self.adding = label, pk, ids, where, adding
        self.claimed = False

    def __str__(self) -> str:
        return f"{self.label} {self.pk} at {self.where}"

    def claim(self, actor: Any) -> None:
        self.claimed = True
        Message.objects.filter(pk__in=self.ids).update(author=actor)
        if self.adding:
            followers.follow(_label(apps.get_model(self.label)), str(self.pk), actor)
        for message in Message.objects.filter(pk__in=self.ids, subtype__isnull=False):
            routing.notify(message)
        if not self.adding and _label(apps.get_model(self.label)) == access.ACCOUNT:
            routing.tell_new_address(self.ids, actor)

    def settle(self) -> None:
        if not self.claimed:
            log.warning("mail.no_actor: %s %s changed with no person", self.label, self.pk)
            self.claim(_system_actor())


def unclaimed() -> list[Open]:
    """The saves of this transaction nobody has claimed (the test fixture fails on any)."""
    held = (getattr(f, "__self__", None) for _, f, *_ in connection.run_on_commit)
    return [o for o in held if isinstance(o, Open) and not o.claimed]


def _system_actor() -> Any:
    from base.accounts.services import system_actor

    try:
        return system_actor()
    except ExternalId.DoesNotExist:  # the data files that make the system actor are loading
        return None
    except ProgrammingError:  # a database migrated back to before the table that names it
        if ExternalId._meta.db_table in connection.introspection.table_names():
            raise
        return None


def validate_tracked(label: str, names: tuple[str, ...]) -> None:
    """Refuse, at start, a field that holds a secret: by its name, as a vault field (or a link to
    one), or as a write-only field of the model's API."""
    from base.view_engine.registry import VIEWSETS

    try:
        model = apps.get_model(label)
    except (LookupError, ValueError):  # not loaded yet: only the names can be judged
        model = None
    write_only = set()
    for key, view in VIEWSETS.items():
        if key.lower() == label:
            for ser in (
                view.api.list_serializer,
                view.api.detail_serializer,
                view.api.write_serializer,
            ):
                extra = getattr(getattr(ser, "Meta", None), "extra_kwargs", {})
                write_only |= {n for n, o in extra.items() if o.get("write_only")}
                declared = getattr(ser, "_declared_fields", {})
                write_only |= {f.source or n for n, f in declared.items() if f.write_only}
    for name in names:
        if any(word in name.lower() for word in SECRET_WORDS):
            raise ImproperlyConfigured(f"{label}: the field {name!r} cannot be tracked (secret)")
        if name in write_only:
            raise ImproperlyConfigured(
                f"{label}: the field {name!r} cannot be tracked (write-only)"
            )
        if model is not None:
            related = getattr(model._meta.get_field(name), "related_model", None)
            if "vault" in (model._meta.app_label, getattr(related, "_meta", model._meta).app_label):
                raise ImproperlyConfigured(f"{label}: the field {name!r} cannot be tracked (vault)")


def sent_by(serializer: Any, visible: Container[str] | None = None) -> set[str]:
    """The names a serializer sends (only its `visible` fields, if given): each field's source, up
    to its first dot; the field's own name where the source is the whole record."""
    return {
        name if field.source == "*" else field.source.split(".")[0]
        for name, field in serializer.fields.items()
        if not field.write_only and (visible is None or name in visible)
    }


def is_sent(name: str, sent: set[str]) -> bool:
    """Whether a tracked field is among them, perhaps as `<name>_id` or `<name>_name`."""
    return bool(sent & {name, f"{name}_id", f"{name}_name"})


@checks.register()
def check_tracked(app_configs: Any = None, **kwargs: Any) -> list[checks.Error]:
    """The chatter shows every tracked value, so each tracked field is one the record's own API
    sends. A field some people may not see is left out by the serializer's `visible_fields` or
    `get_fields` (not in `to_representation`): the chatter then leaves it out too."""
    from base.view_engine.registry import VIEWSETS, declarations

    try:
        declarations()  # imports the modules that declare the APIs
    except ValueError:
        return []  # `check_views` reports it
    errors = []
    views = {label.lower(): view for label, view in VIEWSETS.items()}
    for model in apps.get_models():
        # A proxy's history is its real model's, unless it keeps its own (`own_history`).
        view = views.get(model._meta.label_lower)
        shared = model._meta.proxy and not getattr(model, "own_history", False)
        if shared or view is None or not hasattr(model, "tracked_fields"):
            continue
        sent = sent_by(view.api.detail_serializer())
        errors += [
            checks.Error(
                f"The tracked field '{name}' of {model._meta.label} is not sent by its API: "
                "add it to the detail serializer or take it out of tracked_fields.",
                obj=model._meta.label,
                id="mail.E001",
            )
            for name in model.tracked_fields
            if not is_sent(name, sent)
        ]
    return errors


def _json(value: Any) -> Any:
    return value if value is None or isinstance(value, (bool, int, str)) else str(value)


def _kind(field: Any) -> str:
    if isinstance(field, models.ForeignKey):
        return "link"
    if isinstance(field, models.TextField):
        return "longtext"
    if isinstance(field, models.BooleanField):
        return "boolean"
    if field.choices:
        return "choice"
    return "number" if isinstance(field, models.IntegerField) else "text"


def _label(model: Any) -> str:
    """The model a history is filed under: a proxy's records are its real model's, unless the
    proxy has a page and a history of its own (`own_history`)."""
    own = getattr(model, "own_history", False)
    return str((model if own else model._meta.concrete_model)._meta.label_lower)


def _clean(value: Any) -> Any:
    """A secret pasted into a name by mistake must not outlive its correction."""
    return scrub_text(value) if isinstance(value, str) else value


def _same_records(label: str) -> set[str]:
    """Every label a record of `label` may have history under: the record can be deleted through
    its real model or through a proxy that keeps a history of its own."""
    labels = {label}
    models_: list[Any] = apps.get_models()
    for model in models_:
        if model._meta.proxy and getattr(model, "own_history", False):
            pair = {model._meta.label_lower, str(model._meta.concrete_model._meta.label_lower)}
            if label in pair:
                labels |= pair
    return labels


def purge(label: str, ids: Any) -> None:
    """Delete the chatter of the records `ids` of model `label`, followers included."""
    _purge(label, [str(pk) for pk in ids])


def _purge(label: str, keys: Any) -> None:
    """All or nothing, also for a caller whose own transaction is on another connection."""
    labels = _same_records(label)
    with transaction.atomic():
        messages = Message.objects.filter(model__in=labels, record_id__in=keys)
        clear_history.delete_messages(messages.values_list("pk", flat=True))
        Follower.objects.filter(model__in=labels, record_id__in=keys).delete()


def purge_queryset(queryset: Any) -> None:
    """Delete the chatter of every row of `queryset`, before the rows themselves go, without
    loading them."""
    keys = queryset.order_by().annotate(_key=Cast("pk", models.CharField())).values("_key")
    _purge(_label(queryset.model), keys)


def _deleting(sender: Any, instance: Any, origin: Any = None, **kwargs: Any) -> None:
    """The history goes before its record. For a queryset delete the first row takes the history of
    all of them, in one go; a single record, or a row a cascade reached, takes its own."""
    if not (isinstance(origin, models.QuerySet) and origin.model is sender):
        purge(_label(instance), [instance.pk])
    elif not getattr(origin, "_history_purged", False):
        origin._history_purged = True  # type: ignore[attr-defined]
        purge_queryset(origin)


def _deleted(sender: Any, origin: Any = None, **kwargs: Any) -> None:
    getattr(origin, "__dict__", {}).pop("_history_purged", None)  # it may delete again


def listen(label: str) -> None:
    """A queryset delete and a cascade reach the history through the signals, not `delete()`."""
    pre_delete.connect(_deleting, sender=label, dispatch_uid=label)
    post_delete.connect(_deleted, sender=label, dispatch_uid=label)


def listen_to_proxies() -> None:
    """A delete through a proxy (a service account) signals the proxy, not its real model."""
    for model in apps.get_models():
        if model._meta.proxy and hasattr(model, "track_changes"):
            listen(model._meta.label)


class MailThread(Extends):
    tracked_fields: ClassVar[tuple[str, ...]] = ()
    # False: the record writes no "Created" and no tracked change of its own; people still post.
    automatic: ClassVar[bool] = True
    # The field with the client or project whose own chatter this one follows: a person who sees
    # that only as the way to one environment reads no notes here either.
    chatter_of: ClassVar[str] = ""
    record_actions: ClassVar[tuple[Any, ...]] = (clear_history.ACTION,)
    # True on the extension of a proxy model: its history is read and written under its own name.
    own_history: ClassVar[bool] = False

    def track_subtype(self, changed: set[str]) -> str:
        """The key of the subtype whose followers are told about these changed fields; blank:
        nobody (Odoo's `_track_subtype`)."""
        return ""

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if "_inherit" in cls.__dict__:
            validate_tracked(cls._inherit.lower(), cls.tracked_fields)
            listen(cls._inherit)

    def _tracked(self, only: Any) -> list[Any]:
        fields: list[Any] = [self._meta.get_field(name) for name in self.tracked_fields]
        if only is None:
            return fields
        return [f for f in fields if f.name in only or f.attname in only]

    def save(self, *args: Any, **kwargs: Any) -> None:
        kwargs.update(zip(SAVE_ARGS, args, strict=False))  # Model.save takes them by position too
        if not self.automatic:
            return super().save(**kwargs)
        adding = self._state.adding
        fields = [] if adding else self._tracked(kwargs.get("update_fields"))
        stored: dict[str, Any] = {}
        if fields:
            stored = (
                type(self)
                ._base_manager.filter(pk=self.pk)
                .values(*[f.attname for f in fields])
                .first()
                or {}
            )
        super().save(**kwargs)
        changed = {
            f: (stored.get(f.attname), getattr(self, f.attname))
            for f in fields
            if stored.get(f.attname) != getattr(self, f.attname)
        }
        if not adding and not changed:
            return
        body = CREATED if adding else "Changed: " + ", ".join(f.name for f in changed)
        key = self.track_subtype({f.name for f in changed}) if changed else ""
        message = self._write(body, Subtype.objects.filter(key=key).first() if key else None)
        TrackingValue.objects.bulk_create(
            self._value(message, f, old, new) for f, (old, new) in changed.items()
        )
        frame = sys._getframe(1)  # the caller of save (past Django's `create`), for the fixture
        while "/django/" in frame.f_code.co_filename.replace("\\", "/") and frame.f_back:
            frame = frame.f_back
        where = f"{frame.f_code.co_filename}:{frame.f_lineno}"
        held = Open(self._meta.label, self.pk, [message.pk], where, adding)
        self.__dict__.setdefault("_open", []).append(held)
        if connection.in_atomic_block:
            transaction.on_commit(held.settle)
        else:
            # The commit was now, before the caller could name the person: the system actor stands
            # until `track` does.
            Message.objects.filter(pk=message.pk).update(author=_system_actor())

    def log_line(self, actor: Any, text: str) -> None:
        """A tracking message of its own words, without a changed value: nobody can edit it, and
        it is told to nobody, as a change without a subtype."""
        if self.automatic:
            line = " ".join(_clean(text).split())  # a name in it may hold a line break
            self._write(line, None, _system_actor() if actor is None else actor)

    def _write(self, body: str, subtype: Subtype | None, author: Any = None) -> Message:
        return Message.objects.create(
            author=author,
            model=_label(self),
            record_id=str(self.pk),
            kind=Message.Kind.TRACKING,
            body=body,
            subtype=subtype,
        )

    @staticmethod
    def _value(message: Message, field: Any, old: Any, new: Any) -> TrackingValue:
        kind = _kind(field)
        old, new = (None, None) if kind == "longtext" else (_json(old), _json(new))
        return TrackingValue(
            message=message, field=field.name, field_type=kind, old=_clean(old), new=_clean(new)
        )

    def track_changes(self, actor: Any) -> None:
        if actor is None:
            actor = _system_actor()
        for held in self.__dict__.pop("_open", []):
            if not held.claimed:  # a commit already named the system actor
                held.claim(actor)
