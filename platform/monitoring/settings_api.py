"""Settings > Alerts on the generic model API (decision 0170): channels (with their write-only
secrets), extra recipients, and the read-only delivery log. All administrator-only (the access
file). Signing secrets and header values go to the vault and are in no response. Outgoing email is
a mail server of `base.mail_server`; an email channel only says that email is a way of telling."""

import base64
import binascii
import re
from typing import Any

from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.request import Request

from base.accounts.action_serializers import ActionSerializer, actions
from base.accounts.scoping import Conflict
from base.audit import services as audit
from base.tenancy.models import Environment, Project
from base.vault import services as vault
from base.vault.models import Secret
from base.view_engine.filters import keys_named
from base.view_engine.inputs import WholeRow
from base.view_engine.model_api import ModelAction, ModelAPI, RetiredRule, model_viewset
from monitoring.alert_api import ScopedEnvironmentField, ScopedProjectField
from monitoring.channels import contract
from monitoring.channels.target_check import TargetRefused, check_target
from monitoring.models import AlertRecipient, Channel, Delivery
from monitoring.models.channel import HEADER_PREFIX

SECRET_FIELDS = ("signing_secret", "signing_secret_next")
MIN_SIGNING_BYTES = 16
HEADER_NAME = re.compile(r"^[A-Za-z0-9-]{1,64}$")
RESERVED_HEADERS = ("host", "content-type", "content-length", "transfer-encoding", "connection")
CHANGED = "Somebody else has just changed this channel. Look at it again before you save."


def valid_signing_secret(value: str) -> None:
    try:
        key = base64.b64decode(value.removeprefix("whsec_"), validate=True)
    except binascii.Error as exc:
        raise serializers.ValidationError("Use a whsec_ secret: whsec_ and base64 text.") from exc
    if not value.startswith("whsec_") or len(key) < MIN_SIGNING_BYTES:
        raise serializers.ValidationError("Use a whsec_ secret of at least 16 bytes.")


def valid_headers(lines: list[dict[str, str]]) -> None:
    """A header value must be sendable as is: no line break, latin-1 only; and none of the headers
    the signature or the connection depend on. A name is given once."""
    names = [line["name"].lower() for line in lines]
    if len(set(names)) != len(names):
        raise serializers.ValidationError("Each header is given once.")
    for line in lines:
        name, value = line["name"], line.get("value", "")
        lowered = name.lower()
        if (
            not HEADER_NAME.match(name)
            or lowered.startswith("webhook-")
            or lowered in RESERVED_HEADERS
        ):
            raise serializers.ValidationError(f"The header name {name!r} cannot be used.")
        if "\r" in value or "\n" in value or not _latin1(value):
            raise serializers.ValidationError(
                f"The value of {name} has a character it cannot hold."
            )


def _latin1(value: str) -> bool:
    try:
        value.encode("latin-1")
    except UnicodeEncodeError:
        return False
    return True


def remove_secret(channel: Channel, field: str, actor: Any) -> None:
    secret = Secret.objects.filter(name=channel.secret_name(field)).first()
    if secret is not None:
        vault.remove(actor, secret)


class HeaderLineSerializer(WholeRow, serializers.Serializer[dict[str, str]]):
    name = serializers.CharField(max_length=64)
    value = serializers.CharField(
        write_only=True,
        required=False,
        allow_blank=True,
        trim_whitespace=False,
        style={"input_type": "password"},
    )


class ChannelSerializer(ActionSerializer[Channel]):
    kind = serializers.ChoiceField(choices=[])
    kind_label = serializers.SerializerMethodField()
    signing_secret = serializers.CharField(
        label="Signing secret",
        write_only=True,
        required=False,
        validators=[valid_signing_secret],
        style={"input_type": "password"},
    )
    signing_secret_next = serializers.CharField(
        label="Next signing secret",
        write_only=True,
        required=False,
        validators=[valid_signing_secret],
        style={"input_type": "password"},
    )
    # The complete set of extra headers: a row left out is removed. A value is write-only, so a row
    # that comes back with its value empty keeps the stored one.
    headers = HeaderLineSerializer(many=True, required=False)
    secrets_set = serializers.SerializerMethodField()
    has_next_secret = serializers.SerializerMethodField()
    needs_attention = serializers.SerializerMethodField()

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fields["headers"].reorderable = False  # type: ignore[attr-defined]  # no saved order
        self.fields["kind"].choices = [  # type: ignore[attr-defined]
            (key, kind_label(key)) for key in contract.kinds()
        ]

    def get_kind_label(self, obj: Channel) -> str:
        return kind_label(obj.kind)

    def get_actions(self, obj: Channel) -> dict[str, dict[str, Any]]:
        return actions(
            edit=CHANNEL_API.edit(self.authority, obj),
            delete=CHANNEL_API.delete(self.authority, obj),
            archive=_state_check(False)(self.authority, obj),
            unarchive=_state_check(True)(self.authority, obj),
            remove_next_secret=_next_secret_check(self.authority, obj),
        )

    def get_secrets_set(self, obj: Channel) -> list[str]:
        kind = contract.kinds().get(obj.kind)
        names = [
            self.fields[f].label if f in self.fields else f.replace("_", " ").capitalize()
            for f in (kind.secrets if kind else ())
            if obj.has_secret(f)
        ]
        return [str(name) for name in names] + [line["name"] for line in obj.headers]

    def get_has_next_secret(self, obj: Channel) -> bool:
        return obj.has_secret("signing_secret_next")

    def get_needs_attention(self, obj: Channel) -> bool:
        """The last three deliveries on this channel that were tried all failed."""
        tried = Delivery.objects.filter(channel=obj).exclude(state=Delivery.State.SKIPPED)
        last = tried.order_by("-id").values_list("state", flat=True)[:3]
        return len(last) == 3 and all(s in ("failed", "gave_up") for s in last)

    def validate_headers(self, lines: list[dict[str, str]]) -> list[dict[str, str]]:
        valid_headers(lines)
        return lines

    def validate_kind(self, value: str) -> str:
        if self.instance is not None and value != self.instance.kind:
            raise serializers.ValidationError("A channel keeps its kind.")
        return value

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        kind = attrs.get("kind") or getattr(self.instance, "kind", "")
        if kind == "webhook":
            url = attrs.get("url", getattr(self.instance, "url", ""))
            private = attrs.get("allow_private", getattr(self.instance, "allow_private", False))
            try:
                check_target(url, allow_private=private)
            except TargetRefused as exc:
                raise serializers.ValidationError({"url": str(exc)}) from exc
            if self.instance is None and "signing_secret" not in attrs:
                raise serializers.ValidationError({"signing_secret": "A webhook needs a secret."})
            if self.instance is not None and url != self.instance.url:
                self.ask_secrets_again(attrs)
        moved = (
            self.instance is not None and attrs.get("url", self.instance.url) != self.instance.url
        )
        stored = (
            set() if self.instance is None or moved else set(self.instance.extra_header_fields())
        )
        errors = [
            {"value": ["Enter the value again: this header has none stored."]}
            if not line.get("value") and HEADER_PREFIX + line["name"].lower() not in stored
            else {}
            # a new address without the rows: the record's own are judged, not dropped unseen
            for line in attrs.get(
                "headers", self.instance.headers if self.instance and moved else []
            )
        ]
        if any(errors):
            raise serializers.ValidationError({"headers": errors})
        return attrs

    def ask_secrets_again(self, attrs: dict[str, Any]) -> None:
        """A new address gets both secrets typed again, and never loses the next one unseen."""
        again = {}
        if "signing_secret" not in attrs:
            again["signing_secret"] = "Enter the signing secret again: the address changed."
        if "signing_secret_next" not in attrs and self.instance.has_secret("signing_secret_next"):  # type: ignore[union-attr]
            again["signing_secret_next"] = (
                "Enter the next signing secret again: the address changed. "
                "To drop it, use Remove next secret first."
            )
        if again:
            raise serializers.ValidationError(again)

    def store_secrets(self, channel: Channel, data: dict[str, Any]) -> list[str]:
        actor = self.context["request"].user
        given = {f: data[f] for f in SECRET_FIELDS if f in data}
        lines = data.get("headers")
        given |= {
            HEADER_PREFIX + line["name"].lower(): line.get("value", "") for line in lines or []
        }
        for field, value in given.items():
            if value:  # a header row without a value keeps the stored one
                channel.set_secret(field, value, actor)
        if lines is not None:  # the rows are the whole set
            kept = {HEADER_PREFIX + line["name"].lower() for line in lines}
            for field in channel.extra_header_fields():
                if field not in kept:
                    remove_secret(channel, field, actor)
        return sorted(field for field, value in given.items() if value)

    def create(self, validated_data: dict[str, Any]) -> Channel:
        plain = {k: v for k, v in validated_data.items() if k not in (*SECRET_FIELDS, "headers")}
        with transaction.atomic():
            channel = Channel(**plain)
            channel.audit_actor = self.context["request"].user
            channel.save()
            self.store_secrets(channel, validated_data)
        return channel

    def update(self, instance: Channel, validated_data: dict[str, Any]) -> Channel:
        plain = {k: v for k, v in validated_data.items() if k not in (*SECRET_FIELDS, "headers")}
        with transaction.atomic():
            instance = _locked_as_judged(instance, validated_data)
            changed = sorted(n for n, v in plain.items() if getattr(instance, n) != v)
            channel = super().update(instance, plain)
            changed += self.store_secrets(channel, validated_data)
            if changed:
                audit.record(
                    self.context["request"].user,
                    "monitoring.channel_changed",
                    channel,
                    detail={"name": channel.name, "fields": ",".join(changed)},
                )
        return channel

    class Meta:
        model = Channel
        fields = [
            "id", "name", "kind", "kind_label", "active", "url", "allow_private", "timeout",
            "signing_secret", "signing_secret_next", "headers", "secrets_set", "has_next_secret",
            "needs_attention",
            "actions",
        ]  # fmt: skip
        extra_kwargs = {"timeout": {"min_value": 1, "max_value": contract.MAX_TIMEOUT}}
        read_only_fields = ["active"]  # Archive and Unarchive are the one way
        judged_with = {
            "signing_secret": ["url", "allow_private"],
            "signing_secret_next": ["url", "allow_private"],
            "headers": ["url", "allow_private"],
            "allow_private": ["url"],
            "url": ["allow_private"],
        }


def _locked_as_judged(channel: Channel, data: dict[str, Any]) -> Channel:
    """The row, locked; 409 when it is not what `validate` has judged."""
    judged = (channel.url, channel.allow_private)
    moved = data.get("url", judged[0]) != judged[0]
    channel = get_object_or_404(Channel.objects.select_for_update(), pk=channel.pk)
    # what another save stored meanwhile must not follow a new address
    stored_meanwhile = moved and (
        ("headers" not in data and bool(channel.extra_header_fields()))
        or ("signing_secret_next" not in data and channel.has_secret("signing_secret_next"))
    )
    if (channel.url, channel.allow_private) != judged or stored_meanwhile:
        raise Conflict(CHANGED)
    return channel


def kind_label(key: str) -> str:
    kind = contract.kinds().get(key)
    return (kind.label if kind else "") or key.replace("_", " ").capitalize()


def _state_check(active: bool) -> Any:
    def check(ctx: Any, channel: Channel) -> str | None:
        return CHANNEL_API.edit(ctx, channel) or (
            ("Not archived." if active else "Already archived.")
            if channel.active == active
            else None
        )

    return check


def _state_run(active: bool) -> Any:
    def run(request: Request, channel: Channel, data: dict[str, Any]) -> dict[str, Any]:
        Channel.objects.filter(pk=channel.pk).update(active=active)
        return {"id": channel.pk, "active": active}

    return run


def _next_secret_check(ctx: Any, channel: Channel) -> str | None:
    return CHANNEL_API.edit(ctx, channel) or (
        None if channel.has_secret("signing_secret_next") else "No next signing secret is stored."
    )


def _remove_next_secret(request: Request, channel: Channel, data: dict[str, Any]) -> dict[str, Any]:
    remove_secret(channel, "signing_secret_next", request.user)
    return {"id": channel.pk}


def audited_delete_channel(self: Any, instance: Channel) -> None:
    with transaction.atomic():
        audit.record(
            self.request.user,
            "monitoring.channel_deleted",
            instance,
            detail={"name": instance.name, "kind": instance.kind},
        )
        instance.delete()


def scope_text(row: AlertRecipient) -> str:
    if row.environment_id:
        return f"environment {row.environment_id}"
    return f"project {row.project_id}" if row.project_id else "everything"


class AlertRecipientSerializer(ActionSerializer[AlertRecipient]):
    environment = ScopedEnvironmentField(
        queryset=Environment.objects.none(), required=False, allow_null=True
    )
    project = ScopedProjectField(queryset=Project.objects.none(), required=False, allow_null=True)
    channel_name = serializers.SerializerMethodField()
    environment_name = serializers.CharField(
        source="environment.name", read_only=True, default=None
    )
    project_name = serializers.CharField(source="project.name", read_only=True, default=None)

    def get_channel_name(self, obj: AlertRecipient) -> str | None:
        """An archived channel sends nothing, so the name says it."""
        if obj.channel is None:
            return None
        return obj.channel.name if obj.channel.active else f"{obj.channel.name} (archived)"

    def get_actions(self, obj: AlertRecipient) -> dict[str, dict[str, Any]]:
        return actions(
            edit=ALERT_RECIPIENT_API.edit(self.authority, obj),
            delete=ALERT_RECIPIENT_API.delete(self.authority, obj),
        )

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        was = self.instance  # a partial update keeps what the record already holds
        address = attrs.get("address", was.address if was else "")
        channel = attrs.get("channel", was.channel if was else None)
        environment = attrs.get("environment", was.environment if was else None)
        project = attrs.get("project", was.project if was else None)
        if bool(address) == bool(channel):
            raise serializers.ValidationError("Give an email address or a channel, not both.")
        if environment and project:
            raise serializers.ValidationError("Name an environment or a project, not both.")
        return attrs

    def create(self, validated_data: dict[str, Any]) -> AlertRecipient:
        with transaction.atomic():
            row = super().create(validated_data)
            audit.record(
                self.context["request"].user,
                "monitoring.recipient_added",
                row,
                detail={
                    "address": row.address,
                    "channel": row.channel.name if row.channel else "",
                    "scope": scope_text(row),
                },
            )
        return row

    def update(self, instance: AlertRecipient, validated_data: dict[str, Any]) -> AlertRecipient:
        with transaction.atomic():
            row = super().update(instance, validated_data)
            audit.record(
                self.context["request"].user,
                "monitoring.recipient_changed",
                row,
                detail={
                    "address": row.address,
                    "channel": row.channel.name if row.channel else "",
                    "scope": scope_text(row),
                },
            )
        return row

    class Meta:
        model = AlertRecipient
        fields = [
            "id",
            "address",
            "channel",
            "channel_name",
            "environment",
            "environment_name",
            "project",
            "project_name",
            "actions",
        ]
        judged_with = {
            "address": ["environment", "project"],
            "channel": ["environment", "project"],
            "environment": ["address", "channel", "project"],
            "project": ["address", "channel", "environment"],
        }


def audited_delete_recipient(self: Any, instance: AlertRecipient) -> None:
    with transaction.atomic():
        audit.record(
            self.request.user,
            "monitoring.recipient_removed",
            instance,
            detail={
                "address": instance.address,
                "channel": instance.channel.name if instance.channel else "",
                "scope": scope_text(instance),
            },
        )
        instance.delete()


class DeliverySerializer(ActionSerializer[Delivery]):
    channel_name = serializers.CharField(source="channel.name", read_only=True)
    subject = serializers.CharField(source="incident.subject", read_only=True)
    event_label = serializers.CharField(source="incident.rule.label", read_only=True)
    recipient_name = serializers.SerializerMethodField()

    def get_recipient_name(self, obj: Delivery) -> str:
        if obj.recipient_user is not None:
            return str(obj.recipient_user.username)
        if obj.recipient is None:
            return ""
        channel = obj.recipient.channel
        return obj.recipient.address or (channel.name if channel else "")

    class Meta:
        model = Delivery
        fields = [
            "id", "channel", "channel_name", "incident", "subject", "event_label",
            "message_kind", "recipient_name", "state", "attempts", "next_attempt_at", "last_error",
            "created_at", "sent_at", "actions",
        ]  # fmt: skip
        read_only_fields = fields


def _kind_holds(request: Request, word: str) -> Q:
    labels = {kind: kind_label(kind) for kind in contract.kinds()}
    return Q(kind__in=keys_named(word, labels))


CHANNEL_API = ModelAPI(
    model="monitoring.Channel",
    list_serializer=ChannelSerializer,
    detail_serializer=ChannelSerializer,
    grouped=False,
    # archived rows leave the list and every picker; the Archived filter finds them
    retired=(RetiredRule("active", False, list_only=True),),
    actions=(
        ModelAction(
            key="archive",
            check=_state_check(False),
            run=_state_run(False),
            audit="monitoring.channel_deactivated",
        ),
        ModelAction(
            key="unarchive",
            check=_state_check(True),
            run=_state_run(True),
            audit="monitoring.channel_reactivated",
        ),
        ModelAction(
            key="remove_next_secret",
            check=_next_secret_check,
            run=_remove_next_secret,
            audit="monitoring.channel_next_secret_removed",
        ),
    ),
    filter_params={"active": "active"},
    filter_text={"kind": "kind"},
    ordering=("name",),
    ordering_fields=("id", "name", "kind"),
    search_fields=("name", "url", "kind_label"),
    search_words={"kind_label": _kind_holds},
)
ALERT_RECIPIENT_API = ModelAPI(
    model="monitoring.AlertRecipient",
    list_serializer=AlertRecipientSerializer,
    detail_serializer=AlertRecipientSerializer,
    prepare=lambda rows, ctx, action: rows.select_related("channel", "environment", "project"),
    grouped=False,
    retired=(),
    filter_params={
        "channel": "channel_id",
        "environment": "environment_id",
        "project": "project_id",
    },
    ordering=("id",),
    ordering_fields=("id",),
    search_fields=("address", "channel__name", "environment__name", "project__name"),
)


def _recipient_holds(request: Request, word: str) -> Q:
    """As `get_recipient_name` reads it: the user, else the address, else the channel."""
    return (
        Q(recipient_user__username__icontains=word)
        | Q(recipient__address__icontains=word)
        | Q(recipient__address="", recipient__channel__name__icontains=word)
    )


DELIVERY_API = ModelAPI(
    model="monitoring.Delivery",
    no_new="SHISO records a delivery each time it sends an alert to a channel.",
    list_serializer=DeliverySerializer,
    detail_serializer=DeliverySerializer,
    prepare=lambda rows, ctx, action: rows.select_related(
        "channel", "incident__rule", "recipient_user", "recipient__channel"
    ),
    read_only=True,
    grouped=False,
    retired=(),
    ordering=("-id",),
    ordering_fields=("id", "state", "created_at"),
    filter_params={"channel": "channel_id"},
    filter_text={"state": "state", "message_kind": "message_kind"},
    search_fields=(
        "incident__subject",
        "channel__name",
        "incident__rule__label",
        "recipient_name",
        "last_error",
    ),
    search_words={"recipient_name": _recipient_holds},
)
ChannelViewSet = model_viewset(CHANNEL_API, perform_destroy=audited_delete_channel)
AlertRecipientViewSet = model_viewset(ALERT_RECIPIENT_API, perform_destroy=audited_delete_recipient)
DeliveryViewSet = model_viewset(DELIVERY_API)
