"""The chatter of one record: read, post, edit, delete, followers, mentions and attachments.

Every view finds the record first through `mail.access`: what the person cannot open is a 404,
also for a message or a file they wrote themselves."""

from collections.abc import Callable
from functools import partial
from typing import Any, cast

from django.contrib.auth.views import redirect_to_login
from django.core.files.storage import default_storage
from django.db import transaction
from django.db.models import Max
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_field
from rest_framework import serializers
from rest_framework.exceptions import APIException, NotAuthenticated, ValidationError
from rest_framework.parsers import JSONParser, MultiPartParser
from rest_framework.permissions import SAFE_METHODS
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from base.accounts.idempotency import idempotent
from base.accounts.lists import ListPagination
from base.accounts.models import User
from base.accounts.permissions import IsAuthenticated
from base.accounts.scoping import Conflict, authority_of
from base.audit import services as audit
from base.view_engine.model_api import refuse
from mail import access, attachments, followers, mention, routing
from mail.models import (
    Attachment,
    Channel,
    Follower,
    Message,
    Notification,
    Subtype,
    TrackingValue,
)
from mail.rendering import Renderer
from mail.thread import CREATED

FIXED = "A tracked change cannot be edited or deleted. Clear history removes them all."
EMPTY = "Write something or attach a file."
DELETED = "mail.message_deleted"
BROKEN = "The upload broke off. Send it again."


class TooLarge(APIException):
    status_code = 413
    default_code = "too_large"


class ChatterPersonSerializer(serializers.Serializer[User]):
    id = serializers.IntegerField()
    username = serializers.CharField()
    name = serializers.SerializerMethodField()

    def get_name(self, person: User) -> str:
        return access.person_name(person)


class AttachmentSerializer(serializers.ModelSerializer[Attachment]):
    previewable = serializers.SerializerMethodField()

    def get_previewable(self, attachment: Attachment) -> bool:
        return bool(attachment.image_type)

    class Meta:
        model = Attachment
        fields = ["id", "name", "size", "previewable", "created_at"]
        read_only_fields = fields


class ChangeSerializer(serializers.Serializer[Any]):
    label = serializers.CharField()  # type: ignore[assignment]
    old = serializers.CharField()
    new = serializers.CharField()


class MessageSerializer(serializers.ModelSerializer[Message]):
    author = ChatterPersonSerializer(read_only=True, allow_null=True)
    body = serializers.SerializerMethodField()
    created = serializers.SerializerMethodField()
    changes = serializers.SerializerMethodField()
    attachments = AttachmentSerializer(many=True, read_only=True)
    can_edit = serializers.SerializerMethodField()
    can_delete = serializers.SerializerMethodField()

    def get_body(self, message: Message) -> str:
        """A tracked change's own text holds raw field names, and `changes` says it in words;
        a line without a changed value is written in words already."""
        if message.kind == Message.Kind.TRACKING:
            raw = message.body == CREATED or message.trackingvalue_set.all()
            return "" if raw else message.body
        return mention.named(message.body, self.context["names"])

    def get_created(self, message: Message) -> bool:
        """The record's "Created" entry."""
        return message.kind == Message.Kind.TRACKING and message.body == CREATED

    @extend_schema_field(ChangeSerializer(many=True))
    def get_changes(self, message: Message) -> list[dict[str, str]]:
        renderer: Renderer = self.context["renderer"]
        return renderer.changes(message.trackingvalue_set.all())

    def get_can_edit(self, message: Message) -> bool:
        return may_edit(self.context["request"], message)

    def get_can_delete(self, message: Message) -> bool:
        return may_delete(self.context["request"], message)

    class Meta:
        model = Message
        fields = [
            "id", "kind", "author", "body", "created_at", "edited_at", "created", "changes",
            "attachments", "can_edit", "can_delete",
        ]  # fmt: skip
        read_only_fields = fields


class PageSerializer(serializers.Serializer[Any]):
    count = serializers.IntegerField(help_text="Every entry: the number Clear history confirms")
    next = serializers.CharField(allow_null=True)
    previous = serializers.CharField(allow_null=True)
    unread_up_to = serializers.IntegerField(
        allow_null=True, help_text="Your newest unread notification about this record"
    )
    results = MessageSerializer(many=True)


class PostBody(serializers.Serializer[Any]):
    kind = serializers.ChoiceField([Message.Kind.MESSAGE.value, Message.Kind.NOTE.value])
    body = mention.TextField(default="")
    mentions = serializers.ListField(child=serializers.IntegerField(), default=list)
    files = serializers.ListField(child=serializers.FileField(allow_empty_file=True), default=list)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        if not attrs["body"] and not attrs["files"]:
            raise ValidationError({"body": [EMPTY]})
        return attrs


class EditBody(serializers.Serializer[Any]):
    body = mention.TextField()


class SubtypeSerializer(serializers.ModelSerializer[Subtype]):
    class Meta:
        model = Subtype
        fields = ["key", "name"]


class FollowerSerializer(serializers.Serializer[Follower]):
    id = serializers.IntegerField(source="person_id")
    username = serializers.CharField(source="person.username")
    name = serializers.SerializerMethodField()
    subtypes = serializers.SerializerMethodField()

    def get_name(self, follower: Follower) -> str:
        return access.person_name(follower.person)

    def get_subtypes(self, follower: Follower) -> list[str]:
        return [subtype.key for subtype in follower.subtypes.all()]


class FollowersSerializer(serializers.Serializer[Any]):
    results = FollowerSerializer(many=True)
    subtypes = SubtypeSerializer(many=True)
    following = serializers.BooleanField()
    can_manage = serializers.BooleanField()


class FollowBody(serializers.Serializer[Any]):
    person = serializers.IntegerField(required=False, help_text="Default: yourself")


class SubtypesBody(serializers.Serializer[Any]):
    subtypes = serializers.ListField(child=serializers.CharField())


def may_edit(request: Request, message: Message) -> bool:
    return message.kind != Message.Kind.TRACKING and message.author_id == request.user.pk


def may_delete(request: Request, message: Message) -> bool:
    if message.kind == Message.Kind.TRACKING:
        return False
    return message.author_id == request.user.pk or authority_of(request).is_administrator


class RecordView(APIView):
    """A view about one record; `self.record` is set only for whoever can read it."""

    permission_classes = [IsAuthenticated]

    def find(self, person: Any, model: str, record_id: str) -> Any | None:
        self.api = access.chatter_api(model)
        if not self.api:
            return None
        ctx = None
        # a write asks before its sign-in (`initial`): `self.request.user` would read the form
        if self.request.method in SAFE_METHODS:
            ctx = authority_of(self.request, self.api.capability)
        return access.readable(self.api, person, record_id, ctx)

    def open(self, model: str, record_id: str) -> Any:
        record = self.find(self.request.user, model, record_id)
        if record is None:
            raise Http404
        self.record, self.label, self.key = record, record._meta.label_lower, str(record.pk)
        return record

    def entries(self) -> Any:
        return Message.objects.filter(model=self.label, record_id=self.key)

    def shown(self, messages: Any, many: bool = False) -> Any:
        """The messages as the API gives them, with their tracked values in words."""
        page = list(messages) if many else [messages]
        values = TrackingValue.objects.filter(message__in=[m.pk for m in page])
        named = mention.people_in(m.body for m in page if m.kind != Message.Kind.TRACKING)
        context = {
            "request": self.request,
            "renderer": Renderer(self.api, self.request, values),
            "names": {person.pk: access.person_name(person) for person in named},
        }
        return MessageSerializer(messages, many=many, context=context).data


@extend_schema(parameters=[OpenApiParameter("record_id", str, OpenApiParameter.PATH)])
class MessagesView(RecordView):
    parser_classes = [JSONParser, MultiPartParser]
    takes_large_form = True  # `LimitHandler` limits its files (`base.http.LARGE_FORM`)
    ordering = ("-id",)  # newest first
    ordering_fields = ("id",)

    def initial(self, request: Request, *args: Any, **kwargs: Any) -> None:
        """A post finds its record before its files are read: the CSRF check of a session reads the
        body while the person signs in, and an Idempotency-Key before `post` runs. A form that is
        too large or not whole is refused here, before a used key could answer for it."""
        posting = request.method == "POST"
        if posting:
            self.limit = attachments.LimitHandler()
            request._request.upload_handlers.insert(0, self.limit)
            person = request._request.user
            self.limit.closed = person.is_authenticated and self.find(person, **kwargs) is None
        super().initial(request, *args, **kwargs)
        if posting:
            self.open(**kwargs)
            _ = request.data  # reads the form
            if self.limit.exceeded:
                most = attachments.limit_mb()
                raise TooLarge(f"The files of one message may be at most {most} MB together.")
            if self.limit.broken:
                raise ValidationError({"files": [BROKEN]})

    @extend_schema(responses=PageSerializer, operation_id="mail_messages_list")
    def get(self, request: Request, model: str, record_id: str) -> Response:
        self.open(model, record_id)
        found = self.entries().select_related("author")
        paginator = ListPagination()
        page = paginator.paginate_queryset(
            found.prefetch_related("attachments", "trackingvalue_set"), request, self
        )
        response = paginator.get_paginated_response(self.shown(page, many=True))
        unread = Notification.objects.filter(
            person=cast(User, request.user), channel=Channel.BELL, read_at=None,
            message__model=self.label, message__record_id=self.key,
        ).aggregate(newest=Max("pk"))  # fmt: skip
        response.data = {
            "count": found.count(),
            "unread_up_to": unread["newest"],
            **response.data,
        }
        return response

    def posted(self, pk: int) -> Any:
        """The answer of a repeated post; a deleted message or a cleared history has none."""
        message = self.entries().filter(pk=pk).first()
        if message is None:
            raise Http404
        return self.shown(message)

    @extend_schema(
        request={"multipart/form-data": PostBody, "application/json": PostBody},
        responses={201: MessageSerializer, 413: None},
    )
    @idempotent(canonical=attachments.same_request, redraw=posted)
    def post(self, request: Request, model: str, record_id: str) -> Response:
        body = PostBody(data=request.data)
        body.is_valid(raise_exception=True)
        message = self.write(**body.validated_data)
        return Response(self.shown(message), status=201)

    def write(self, *, kind: str, body: str, mentions: list[int], files: list[Any]) -> Message:
        author = cast(User, self.request.user)
        people = access.readers(self.api, self.key, mentions) if mentions else []
        people.sort(key=lambda person: mentions.index(person.pk))  # as picked, for namesakes
        subtype = None
        if kind == Message.Kind.MESSAGE:
            subtype = Subtype.objects.get(key=followers.DISCUSSIONS)
        try:
            with transaction.atomic():
                message = Message.objects.create(
                    model=self.label,
                    record_id=self.key,
                    author=author,
                    kind=kind,
                    body=mention.mark(body, people),
                    subtype=subtype,
                )
                attachments.store(message, files)
                followers.follow(self.label, self.key, author)
                routing.notify(message, [person.pk for person in people])
        except Exception:
            attachments.discard(attachments.checksums_of(files))
            raise
        return message


class MessageView(RecordView):
    """One message by its id; the record it is on decides who finds it."""

    def change(self, pk: int, allowed: Callable[[Request, Message], bool], action: str) -> Message:
        """The message, locked, once this person may do `action`; the event names no text, and of a
        deleted message whose it was and how many files went with it."""
        message = Message.objects.select_for_update(of=("self",)).filter(pk=pk).first()
        if message is None:  # without words, as for a record this person cannot open
            raise Http404
        self.open(message.model, message.record_id)
        if message.kind == Message.Kind.TRACKING:
            raise Conflict(FIXED)
        if not allowed(self.request, message):
            refuse(self.request, self)
        detail: dict[str, Any] = {"message": message.pk}
        if action == DELETED:
            detail |= {"author": message.author_id, "attachments": message.attachments.count()}
        audit.record(cast(User, self.request.user), action, self.record, detail=detail)
        return message

    @extend_schema(request=EditBody, responses=MessageSerializer)
    def patch(self, request: Request, pk: int) -> Response:
        with Denials(), transaction.atomic():
            message = self.change(pk, may_edit, "mail.message_edited")
            data = EditBody(data=request.data)
            data.is_valid(raise_exception=True)
            if not data.validated_data["body"] and not message.attachments.exists():
                raise ValidationError({"body": [EMPTY]})
            # an edit keeps the mentions it had and tells nobody
            people = mention.people_in([message.body])
            message.body = mention.mark(data.validated_data["body"], people)
            message.edited_at = timezone.now()
            message.save(update_fields=["body", "edited_at"])
        return Response(self.shown(message))

    @extend_schema(responses={204: None})
    def delete(self, request: Request, pk: int) -> Response:
        with Denials(), transaction.atomic():
            message = self.change(pk, may_delete, DELETED)
            routing.withdraw([message.pk])
            message.delete()
        return Response(status=204)


class Denials:
    """Around a transaction: a refusal inside it rolled its audit row back, so write it again."""

    def __enter__(self) -> None:
        return None

    def __exit__(self, kind: Any, exc: Any, trace: Any) -> None:
        if write := getattr(exc, "write_denial", None):
            write()


@extend_schema(parameters=[OpenApiParameter("record_id", str, OpenApiParameter.PATH)])
class FollowersView(RecordView):
    def can_manage(self) -> bool:
        held_of = partial(authority_of, self.request, fresh_in_writes=True)
        return access.may_write(authority_of(self.request), self.record, held_of)

    def following(self) -> Any:
        found = Follower.objects.filter(model=self.label, record_id=self.key)
        return found.select_related("person").prefetch_related("subtypes").order_by("pk")

    @extend_schema(responses=FollowersSerializer, operation_id="mail_followers_list")
    def get(self, request: Request, model: str, record_id: str) -> Response:
        self.open(model, record_id)
        found = list(self.following())
        can_manage = self.can_manage()
        if not can_manage:  # who followed for a former client is not this one's to know
            among = [f.person_id for f in found]
            now = {p.pk for p in access.readers(self.api, self.key, among)}
            found = [f for f in found if f.person_id in now]
        data = {
            "results": found,
            "subtypes": followers.subtypes_of(self.label),
            "following": any(f.person_id == request.user.pk for f in found),
            "can_manage": can_manage,
        }
        return Response(FollowersSerializer(data).data)

    @extend_schema(request=FollowBody, responses={201: FollowerSerializer})
    def post(self, request: Request, model: str, record_id: str) -> Response:
        self.open(model, record_id)
        body = FollowBody(data=request.data)
        body.is_valid(raise_exception=True)
        person = body.validated_data.get("person", request.user.pk)
        if person != request.user.pk and not self.can_manage():
            refuse(request, self)
        found = access.readers(self.api, self.key, [person])
        if not found:
            raise ValidationError({"person": ["This person cannot open this record."]})
        with transaction.atomic():
            followers.follow(self.label, self.key, found[0])
        return Response(FollowerSerializer(self.following().get(person=person)).data, status=201)


@extend_schema(parameters=[OpenApiParameter("record_id", str, OpenApiParameter.PATH)])
class FollowerView(FollowersView):
    http_method_names = ["patch", "delete", "options"]

    def mine_or_managed(self, model: str, record_id: str, person: int) -> Follower:
        self.open(model, record_id)
        if person != self.request.user.pk and not self.can_manage():
            refuse(self.request, self)
        return cast(Follower, get_object_or_404(self.following(), person=person))

    def note(self, action: str, person: int) -> None:
        """What was done to another person's following; a person's own is their choice."""
        user = cast(User, self.request.user)
        if person != user.pk:
            audit.record(user, action, self.record, detail={"person": person})

    @extend_schema(request=SubtypesBody, responses=FollowerSerializer)
    def patch(self, request: Request, model: str, record_id: str, person: int) -> Response:
        follower = self.mine_or_managed(model, record_id, person)
        body = SubtypesBody(data=request.data)
        body.is_valid(raise_exception=True)
        keys = set(body.validated_data["subtypes"])
        found = list(followers.subtypes_of(self.label).filter(key__in=keys))
        if len(found) != len(keys):
            raise ValidationError({"subtypes": ["Unknown subtype for this record."]})
        with transaction.atomic():
            follower.subtypes.set(found)
            self.note("mail.follower_changed", person)
        return Response(FollowerSerializer(self.following().get(pk=follower.pk)).data)

    @extend_schema(responses={204: None})
    def delete(self, request: Request, model: str, record_id: str, person: int) -> Response:
        follower = self.mine_or_managed(model, record_id, person)
        with transaction.atomic():
            follower.delete()
            self.note("mail.follower_removed", person)
        return Response(status=204)


@extend_schema(parameters=[OpenApiParameter("record_id", str, OpenApiParameter.PATH)])
class MentionsView(RecordView):
    @extend_schema(responses=ChatterPersonSerializer(many=True))
    def get(self, request: Request, model: str, record_id: str) -> Response:
        """The people a post on this record can mention."""
        self.open(model, record_id)
        found: Any = access.readers(self.api, self.key)
        return Response(ChatterPersonSerializer(found, many=True).data)


@extend_schema(parameters=[OpenApiParameter("record_id", str, OpenApiParameter.PATH)])
class AttachmentsView(RecordView):
    @extend_schema(responses=AttachmentSerializer(many=True))
    def get(self, request: Request, model: str, record_id: str) -> Response:
        self.open(model, record_id)
        found = Attachment.objects.filter(message__in=self.entries()).order_by("-pk")
        return Response(AttachmentSerializer(found, many=True).data)


class FileView(RecordView):
    inline = False  # True: the preview route, for images only

    def handle_exception(self, exc: Exception) -> Any:
        """A link in an email opens in a browser: whoever is signed out there signs in first."""
        wants_page = "text/html" in self.request.META.get("HTTP_ACCEPT", "")
        if isinstance(exc, NotAuthenticated) and wants_page:
            return redirect_to_login(self.request.get_full_path())
        return super().handle_exception(exc)

    @extend_schema(responses={(200, "application/octet-stream"): OpenApiTypes.BINARY, 404: None})
    def get(self, request: Request, pk: int) -> FileResponse:
        found = Attachment.objects.select_related("message").filter(pk=pk).first()
        if found is None:  # without words, as for a record this person cannot open
            raise Http404
        self.open(found.message.model, found.message.record_id)
        where = attachments.path(found.checksum)
        if (self.inline and not found.image_type) or not default_storage.exists(where):
            raise Http404
        response = FileResponse(
            default_storage.open(where),
            as_attachment=not self.inline,
            filename=found.name,
            content_type=found.image_type if self.inline else "application/octet-stream",
        )
        response["X-Content-Type-Options"] = "nosniff"
        response["Cache-Control"] = "private, no-cache"  # access is asked every time
        return response
