"""The inbox: a person's own notifications, of records whose chatter they can open now.

The record rule gives the person's own rows and `readable_now` takes out what they can no longer
open, so the list, its count, the export and every action agree. The bell reads this same list."""

from collections import defaultdict
from functools import cached_property
from types import SimpleNamespace
from typing import Any, cast

from django.apps import apps
from django.db.models import (
    Case,
    CharField,
    Exists,
    F,
    OuterRef,
    Q,
    QuerySet,
    Subquery,
    TextField,
    Value,
    When,
)  # fmt: skip
from django.db.models.functions import Cast, Concat
from django.utils import timezone
from rest_framework import serializers
from rest_framework.request import Request

from base.accounts.action_serializers import ActionSerializer, actions
from base.accounts.authority import AuthorityContext
from base.accounts.models import User
from base.accounts.read_api import shown_name
from base.accounts.scoping import authority_of
from base.audit.targets import describe, type_label, type_words
from base.view_engine.model_api import ModelAction, ModelAPI, model_viewset
from base.view_engine.registry import declarations
from mail import access, live, mention
from mail.models import Attachment, Message, Notification, TrackingValue
from mail.rendering import Renderer

LINE = 140  # characters of the text shown in a row
ALREADY = "You have read this."
WHICH = "Say which to mark: `ids`, or `up_to` (with `model` and `record_id` for one record)."
# read after the author's name
NEW_ADDRESS = "Changed your email address. If it is wrong, ask an administrator."
OWN_ACCOUNT = {"name": "Your account", "href": "/preferences"}


def together(*paths: str) -> Concat:
    """The texts at `paths` in one, a space before each."""
    parts = [part for path in paths for part in (Value(" "), F(path))]
    return Concat(*parts, output_field=TextField())


def words_of(api: Any) -> Subquery | None:
    """What the search looks in for the record of a row: its own texts that its list searches (not
    those of a linked record, nor a name its list computes), and the project shown beside an
    environment or an incident.
    shortcut: an operation's heading is not in the database, so it is not found; store it there
    if people miss it."""
    model = apps.get_model(api.model)
    form = declarations()[api.model].form
    shown = api.list_serializer().fields.get(form.title_context)
    own = {f.name for f in model._meta.concrete_fields if isinstance(f, (CharField, TextField))}
    paths = [path for path in api.search_fields if path in own]
    if shown and shown.source != "*":  # "*": computed, so not a column to search
        paths.append(shown.source.replace(".", "__"))
    if not paths:
        return None
    key = Cast(OuterRef("message__record_id"), model._meta.pk)
    return Subquery(model._base_manager.filter(pk=key).values(_words=together(*paths)))


def new_address_of(person: int) -> Q:
    """The one row of a person's own account they see without the right to read it: somebody
    changed their email address (`routing.tell_new_address`)."""
    changed = TrackingValue.objects.filter(message=OuterRef("message"), field="email")
    return Q(
        Exists(changed),
        message__model=access.ACCOUNT,
        message__record_id=str(person),
        message__kind=Message.Kind.TRACKING,
    )


def about_own_account(row: Notification) -> bool:
    """Of a person's own account only `new_address_of` writes a tracked change to their bell."""
    message = row.message
    own = message.model == access.ACCOUNT and message.record_id == str(row.person_id)
    return own and message.kind == Message.Kind.TRACKING


def readable_now(
    rows: QuerySet[Notification], ctx: AuthorityContext, action: str | None
) -> QuerySet[Notification]:
    """The rows whose record's chatter this person can open now: a right that was withdrawn hides
    them, and one that returns brings them back."""
    records: defaultdict[str, set[str]] = defaultdict(set)
    found = rows.order_by().values_list("message__model", "message__record_id").distinct()
    for label, pk in found:
        records[label].add(pk)
    shown = Q(pk__in=[])
    names = []
    user = ctx.user() if records else None
    for label, ids in records.items():
        if api := access.chatter_api(label):  # None: its module is gone
            seen = access.readable_ids(api, user, ids)
            shown |= Q(message__model=label, message__record_id__in=seen)
            if words := words_of(api):
                names.append(When(message__model=label, then=words))
    if user:
        shown |= new_address_of(user.pk)
    state = Case(When(read_at=None, then=Value("unread")), default=Value("read"))
    # The search asks for the columns by their names, so the query has them too.
    return (
        rows.filter(shown)
        .annotate(
            state=state,
            record=Case(*names, default=Value(""), output_field=TextField()),
            author=shown_name("message__author__"),
            # a tracked change is stored as raw field names and shown in words: not searched
            text=Case(
                When(message__kind=Message.Kind.TRACKING, then=Value("")),
                default=F("message__body"),
                output_field=TextField(),
            ),
        )
        .select_related("message__author")
    )


def one_line(text: str) -> str:
    line = " ".join(text.split())
    return line if len(line) <= LINE else line[: LINE - 1] + "…"


class Page:
    """What the rows of one page need, looked up once for all of them."""

    def __init__(self, rows: list[Notification], request: Request) -> None:
        messages = [row.message for row in rows]
        targets: Any = [
            SimpleNamespace(target_type=m.model, target_id=m.record_id) for m in messages
        ]
        self.records = describe(targets, request)
        written = [m.body for m in messages if m.kind != Message.Kind.TRACKING]
        self.names = {p.pk: access.person_name(p) for p in mention.people_in(written)}
        self.files: defaultdict[int, int] = defaultdict(int)
        without_text = [m.pk for m in messages if not m.body]
        for pk in Attachment.objects.filter(message__in=without_text).values_list(
            "message_id", flat=True
        ):
            self.files[pk] += 1
        tracked = {m.pk: m.model for m in messages if m.kind == Message.Kind.TRACKING}
        self.values: defaultdict[int, list[TrackingValue]] = defaultdict(list)
        by_model: defaultdict[str, list[TrackingValue]] = defaultdict(list)
        for value in TrackingValue.objects.filter(message__in=tracked).order_by("pk"):
            self.values[value.message_id].append(value)
            by_model[tracked[value.message_id]].append(value)
        self.renderers = {
            label: Renderer(access.chatter_api(label), request, values)
            for label, values in by_model.items()
        }

    def text(self, message: Message) -> str:
        # a tracked change's own text holds raw field names; a program's line has no values
        if message.kind == Message.Kind.TRACKING and self.values.get(message.pk):
            renderer = self.renderers.get(message.model)
            changes = renderer.changes(self.values[message.pk]) if renderer else []
            return one_line(
                ", ".join(f"{c['label']}: {c['old']} → {c['new']}" for c in changes) or "Changed"
            )
        if not message.body:
            count = self.files[message.pk]
            return f"{count} file{'' if count == 1 else 's'}"
        return one_line(mention.named(message.body, self.names))


class NotificationSerializer(ActionSerializer[Notification]):
    record = serializers.SerializerMethodField()
    record_context = serializers.SerializerMethodField()
    record_type = serializers.SerializerMethodField()
    href = serializers.SerializerMethodField()
    author = serializers.SerializerMethodField()
    text = serializers.SerializerMethodField()
    created_at = serializers.DateTimeField(source="message.created_at", read_only=True)
    state = serializers.CharField(read_only=True)

    @cached_property
    def page(self) -> Page:
        rows: Any = self.parent.instance if self.parent else [self.instance]
        return Page(list(rows), self.context["request"])

    def _target(self, row: Notification) -> dict[str, str]:
        if about_own_account(row):
            return OWN_ACCOUNT
        return self.page.records.get((row.message.model, row.message.record_id), {})

    def get_record(self, row: Notification) -> str:
        return self._target(row).get("name", "")

    def get_record_context(self, row: Notification) -> str:
        return self._target(row).get("context", "")

    def get_record_type(self, row: Notification) -> str:
        # none for one's own account: "Person" would read as a record about somebody
        return "" if about_own_account(row) else type_label(row.message.model)

    def get_href(self, row: Notification) -> str:
        return self._target(row).get("href", "")

    def get_author(self, row: Notification) -> str:
        return access.author_name(row.message.author)

    def get_text(self, row: Notification) -> str:
        return NEW_ADDRESS if about_own_account(row) else self.page.text(row.message)

    def get_actions(self, row: Notification) -> dict[str, dict[str, Any]]:
        return actions(read=check_unread(self.authority, row))

    class Meta:
        model = Notification
        fields = [
            "id", "record", "record_context", "record_type", "href", "author", "text", "created_at",
            "state", "actions",
        ]  # fmt: skip
        read_only_fields = fields


class ReadBody(serializers.Serializer[Any]):
    ids = serializers.ListField(
        child=serializers.IntegerField(), required=False, allow_empty=False, max_length=1000
    )
    up_to = serializers.IntegerField(
        required=False, help_text="The newest one the person has seen; what came later stays unread"
    )
    model = serializers.CharField(required=False)
    record_id = serializers.CharField(required=False)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        one_record = {"model", "record_id"} & set(attrs)
        if ("ids" in attrs) == ("up_to" in attrs) or (
            one_record and (len(one_record) == 1 or "ids" in attrs)
        ):
            raise serializers.ValidationError(WHICH)
        return attrs


def check_unread(ctx: AuthorityContext, row: Any) -> str | None:
    return ALREADY if row.read_at else None


def mark_read(request: Request, which: Q) -> dict[str, Any]:
    """Mark the person's own unread rows of `which`; reading is not written to the audit log."""
    rows = NOTIFICATION_API.rows(authority_of(request)).filter(which, read_at=None)
    ids = list(rows.values_list("pk", flat=True))
    count = Notification.objects.filter(pk__in=ids).update(read_at=timezone.now())
    if count:
        live.wake([cast(User, request.user).pk])  # their other windows
    return {"read": count}


def run_read_many(request: Request, row: None, data: dict[str, Any]) -> dict[str, Any]:
    if "ids" in data:
        return mark_read(request, Q(pk__in=data["ids"]))
    which = Q(pk__lte=data["up_to"])
    if "model" in data:
        which &= Q(message__model=data["model"], message__record_id=data["record_id"])
    return mark_read(request, which)


NOTIFICATION_API = ModelAPI(
    model="mail.Notification",
    no_new="SHISO sends you a notification when something that concerns you happens.",
    list_serializer=NotificationSerializer,
    detail_serializer=NotificationSerializer,
    prepare=readable_now,
    list_only=True,
    creates=False,
    grouped=False,
    retired=(),
    actions=(
        ModelAction(
            key="read",
            check=check_unread,
            run=lambda request, row, data: mark_read(request, Q(pk=row.pk)),
        ),
        ModelAction(key="read", run=run_read_many, arguments=ReadBody, detail=False),
    ),
    ordering=("-id",),
    ordering_fields=("id",),
    filter_text={"state": "state"},
    search_fields=("record", "record_type", "author", "text"),
    search_words={"record_type": type_words("message__model")},
)  # fmt: skip
NotificationViewSet = model_viewset(NOTIFICATION_API)
