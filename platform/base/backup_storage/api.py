"""The generic API of backup destinations. Administrators write; everybody else sees the names and
the protection of those of their own clients and of the shared ones, and not where they are."""

from typing import Any

from django.db import transaction
from rest_framework import serializers
from rest_framework.request import Request

from base.accounts.action_serializers import ActionSerializer, actions
from base.accounts.scoping import Conflict
from base.backup_storage import services
from base.backup_storage.connection import StorageError, checked_address, read_endpoint
from base.backup_storage.kinds import KINDS
from base.backup_storage.models import Destination
from base.view_engine.model_api import (
    ModelAction,
    ModelAPI,
    RetiredRule,
    model_viewset,
)

CHANGED = "Somebody else has just changed this destination. Look at it again before you save."
KIND_STAYS = "The kind of a destination cannot change. Add a new destination."
ENTER_AGAIN = "Enter the secret key again: the address or the access key ID changed."
# What a person sees who is no administrator.
OPEN_FIELDS = {
    "id", "name", "kind", "kind_label", "client", "client_name", "active", "protection",
    "protection_label", "actions",
}  # fmt: skip


def _kind_check(destination: Destination) -> str | None:
    kind = KINDS.get(destination.kind)
    return services.ON_A_SERVER if kind and kind.remote is None else None


def _test_check(ctx: Any, destination: Destination) -> str | None:
    return DESTINATION_API.edit(ctx, destination) or _kind_check(destination)


def _state_check(active: bool) -> Any:
    def check(ctx: Any, destination: Destination) -> str | None:
        already = "Not archived." if active else "Already archived."
        return DESTINATION_API.edit(ctx, destination) or (
            already if destination.active == active else None
        )

    return check


def _state_run(active: bool) -> Any:
    def run(request: Request, destination: Destination, data: dict[str, Any]) -> dict[str, Any]:
        Destination.objects.filter(pk=destination.pk).update(active=active)
        return {"id": destination.pk, "active": active}

    return run


def _run_test(request: Request, destination: Destination, data: dict[str, Any]) -> dict[str, Any]:
    try:
        found = services.test(destination.pk, request.user)
    except services.Busy as busy:
        raise Conflict(str(busy)) from None
    if found is None:
        raise Conflict(CHANGED)
    return {"id": destination.pk, "ok": found.ok, "result": found.text}


class DestinationSerializer(ActionSerializer[Destination]):
    kind = serializers.CharField(max_length=20)
    kind_label = serializers.SerializerMethodField()
    client_name = serializers.CharField(source="client.name", read_only=True, default="")
    protection_label = serializers.CharField(source="get_protection_display", read_only=True)
    unused_because = serializers.SerializerMethodField()
    secret_key = serializers.CharField(
        write_only=True,
        required=False,
        max_length=500,
        style={"input_type": "password"},
        help_text="Write only: it can be replaced, never shown again.",
    )
    has_secret = serializers.SerializerMethodField()

    def get_kind_label(self, obj: Destination) -> str:
        return KINDS[obj.kind].label if obj.kind in KINDS else obj.kind

    def get_unused_because(self, obj: Destination) -> str:
        return services.unused_because(obj)

    def get_has_secret(self, obj: Destination) -> bool:
        return obj.has_secret()

    def get_actions(self, obj: Destination) -> dict[str, dict[str, Any]]:
        return actions(
            edit=DESTINATION_API.edit(self.authority, obj),
            delete=DESTINATION_API.delete(self.authority, obj),
            test=_test_check(self.authority, obj),
            archive=_state_check(False)(self.authority, obj),
            unarchive=_state_check(True)(self.authority, obj),
        )

    def visible_fields(self) -> set[str]:
        fields = super().visible_fields()
        return fields if self.authority.is_administrator else fields & OPEN_FIELDS

    class Meta:
        model = Destination
        fields = [
            "id", "name", "kind", "kind_label", "client", "client_name", "active", "endpoint",
            "region", "bucket", "folder", "access_key_id", "secret_key", "has_secret",
            "allow_private", "protection", "protection_label", "protection_reason",
            "protection_seen_at", "unused_because", "tested_at", "test_ok", "test_result",
            "actions",
        ]  # fmt: skip
        read_only_fields = [
            "id", "active", "protection", "protection_reason", "protection_seen_at", "tested_at",
            "test_ok", "test_result",
        ]  # fmt: skip
        judged_with = {
            "secret_key": ["endpoint", "access_key_id", "allow_private"],
            "allow_private": ["endpoint"],
            "endpoint": ["allow_private"],
        }

    def validate_secret_key(self, value: str) -> str:
        if not value.isprintable():
            raise serializers.ValidationError("Enter the secret key as the storage shows it.")
        return value

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        was = self.instance
        values = {**(was or Destination()).place(), **attrs}
        kind = KINDS.get(values["kind"])
        if kind is None:
            raise serializers.ValidationError({"kind": "This kind of storage is not known."})
        if was and values["kind"] != was.kind:
            raise serializers.ValidationError({"kind": KIND_STAYS})
        if was is None or any(values[name] != getattr(was, name) for name in Destination.PLACE):
            wrong = kind.clean(values) or self._address(values)
            if wrong:
                raise serializers.ValidationError(wrong)
        if "secret_key" not in attrs:
            self._login(values)
        return attrs

    @staticmethod
    def _address(values: dict[str, Any]) -> dict[str, str]:
        if not values["endpoint"]:
            return {}
        try:
            place = read_endpoint(values["endpoint"])
            checked_address(place, allow_private=values["allow_private"])
        except StorageError as error:
            return {"endpoint": str(error)}
        return {}

    def _login(self, values: dict[str, Any]) -> None:
        """A stored login never goes to a place it was not entered for."""
        was = self.instance
        if was is None:
            if values["access_key_id"]:
                raise serializers.ValidationError({"secret_key": "Enter the secret key."})
        elif was.has_secret() and any(
            values[name] != getattr(was, name) for name in ("endpoint", "access_key_id")
        ):
            raise serializers.ValidationError({"secret_key": ENTER_AGAIN})

    def create(self, validated_data: dict[str, Any]) -> Destination:
        secret = validated_data.pop("secret_key", "")
        destination = Destination(**validated_data)
        destination.forget_proof()
        with transaction.atomic():
            destination.save()
            if secret:
                destination.set_secret(secret, self.context["request"].user)
        self._test_later(destination)
        return destination

    def update(self, instance: Destination, validated_data: dict[str, Any]) -> Destination:
        secret = validated_data.pop("secret_key", "")
        with transaction.atomic():
            before = instance.place()
            instance = Destination.objects.select_for_update().get(pk=instance.pk)
            if instance.place() != before:
                raise Conflict(CHANGED)  # `validate` has judged another place
            self._may_move(instance, validated_data)
            for name, value in validated_data.items():
                setattr(instance, name, value)
            moved = instance.place() != before or bool(secret)
            if moved:
                instance.forget_proof()
            if secret:
                instance.set_secret(secret, self.context["request"].user)
            instance.save()
        if moved:
            self._test_later(instance)
        return instance

    @staticmethod
    def _may_move(locked: Destination, values: dict[str, Any]) -> None:
        moved = [n for n in Destination.STAYS if n in values and values[n] != getattr(locked, n)]
        if moved and (why := locked.stays_because()):
            raise serializers.ValidationError(dict.fromkeys(moved, why))

    def _test_later(self, destination: Destination) -> None:
        """Once the save is certain: no storage server holds a transaction open, or undoes it."""
        if _kind_check(destination) is None:
            pk, actor = destination.pk, self.context["request"].user
            transaction.on_commit(lambda: services.test(pk, actor), robust=True)


DESTINATION_API = ModelAPI(
    model="backup_storage.Destination",
    prepare=lambda queryset, ctx, action: queryset.select_related("client"),
    list_serializer=DestinationSerializer,
    detail_serializer=DestinationSerializer,
    audited=True,
    declared=False,  # its page comes later
    grouped=False,
    retired=(RetiredRule("active", value=False, list_only=True),),
    actions=(
        # Not atomic: it asks another machine first and writes afterwards. With an
        # `Idempotency-Key` the whole call runs in a transaction all the same, so only one test
        # runs at a time (`services.test`).
        ModelAction(key="test", check=_test_check, run=_run_test, atomic=False),
        ModelAction(
            key="archive",
            check=_state_check(False),
            run=_state_run(False),
            audit="destination.archived",
        ),
        ModelAction(
            key="unarchive",
            check=_state_check(True),
            run=_state_run(True),
            audit="destination.unarchived",
        ),
    ),
    filter_params={"client": "client_id", "active": "active"},
    filter_text={"kind": "kind", "protection": "protection"},
    ordering=("name", "id"),
    # Only what everybody may see: the order of a hidden value would tell it.
    ordering_fields=("id", "name", "kind", "protection"),
    search_fields=("name",),
)
DestinationViewSet = model_viewset(DESTINATION_API, standalone=True)
