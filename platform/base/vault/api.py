"""Settings > Secrets: administrators set, replace and delete secrets; nobody reads one back.

`value` is write-only: it is accepted on create and edit and is in no response, list, search,
ordering or condition. The stored request digest of an Idempotency-Key request holds a keyed hash
of the value, never a plain hash (a short secret could be guessed from the digest).
"""

from collections.abc import Mapping
from typing import Any

from django.utils.crypto import salted_hmac
from rest_framework import mixins, serializers
from rest_framework.request import Request

from base.accounts.action_serializers import ActionSerializer, actions
from base.accounts.idempotency import idempotent
from base.vault import services
from base.vault.models import Secret
from base.view_engine.model_api import ModelAPI, model_viewset


class SecretSerializer(ActionSerializer[Secret]):
    value = serializers.CharField(
        write_only=True,
        trim_whitespace=False,
        max_length=10_000,
        style={"input_type": "password"},
        help_text="Write only: it can be replaced, never shown again.",
    )

    class Meta:
        model = Secret
        fields = ["id", "name", "description", "value", "updated_at", "actions"]
        read_only_fields = ["id", "updated_at"]
        # the column is wider, for SHISO's own names; going back narrows it under a person's
        extra_kwargs = {"name": {"max_length": 100}}

    def get_actions(self, obj: Secret) -> dict[str, dict[str, Any]]:
        return actions(
            edit=SECRET_API.edit(self.authority, obj), delete=SECRET_API.delete(self.authority, obj)
        )

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        if self.instance is not None:
            if attrs.get("name", self.instance.name) != self.instance.name:
                raise serializers.ValidationError({"name": "A secret keeps its name."})
            if "value" not in attrs:
                raise serializers.ValidationError({"value": "Enter the new value."})
        return attrs

    def create(self, validated_data: dict[str, Any]) -> Secret:
        return services.store(
            self.context["request"].user,
            validated_data["name"],
            validated_data["value"],
            validated_data.get("description", ""),
        )

    def update(self, instance: Secret, validated_data: dict[str, Any]) -> Secret:
        return services.store(
            self.context["request"].user,
            instance.name,
            validated_data["value"],
            validated_data.get("description"),
        )


def masked(data: Any) -> Any:
    """The request as the idempotency digest sees it: the value replaced by a keyed hash."""
    if not isinstance(data, Mapping) or "value" not in data:
        return data
    keyed = salted_hmac("shiso.vault.digest", str(data["value"])).hexdigest()
    return {**data, "value": keyed}


@idempotent(canonical=masked)
def create_secret(self: Any, request: Request, *args: Any, **kwargs: Any) -> Any:
    return mixins.CreateModelMixin.create(self, request, *args, **kwargs)


@idempotent(canonical=masked)
def update_secret(self: Any, request: Request, *args: Any, **kwargs: Any) -> Any:
    return mixins.UpdateModelMixin.update(self, request, *args, **kwargs)


def destroy_secret(self: Any, instance: Secret) -> None:
    services.remove(self.request.user, instance)


# Who may read and write is `security/ir.model.access.csv` (administrators only).
SECRET_API = ModelAPI(
    model="vault.Secret",
    list_serializer=SecretSerializer,
    detail_serializer=SecretSerializer,
    grouped=False,
    ordering=("name",),
    ordering_fields=("id", "name", "updated_at"),
    search_fields=("name", "description"),
)
SecretViewSet = model_viewset(
    SECRET_API, create=create_secret, update=update_secret, perform_destroy=destroy_secret
)
