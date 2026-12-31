"""Saved filters are declared URL state, interpreted afresh for each reader."""

from functools import cached_property
from typing import Any, cast

from django.db import transaction
from django.db.models import QuerySet
from django.http import Http404
from drf_spectacular.utils import (
    OpenApiParameter,
    extend_schema,
    extend_schema_field,
    extend_schema_view,
)
from rest_framework import mixins, serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.request import Request
from rest_framework.response import Response

from base.accounts import action_reasons
from base.accounts.api import IsAdministrator
from base.accounts.authority import AuthorityContext
from base.accounts.idempotency import idempotent
from base.accounts.list_permissions import may_read
from base.accounts.models import SavedFilter, User
from base.audit import services as audit
from base.view_engine.conditions import trim_conditions, validate_conditions
from base.view_engine.declarations import ModelViews
from base.view_engine.filters import field_of, search_terms
from base.view_engine.group_keys import group_keys
from base.view_engine.model_api import DeclaredModelViewSet, ModelAPI, model_viewset
from base.view_engine.registry import declarations
from base.view_engine.trimming import trimmed


def model_for(request: Request, key: str) -> ModelViews:
    declaration = declarations().get(key)
    if declaration is None or not may_read(request, declaration.view):
        raise Http404
    return declaration


def _searches(state: dict[str, Any], options: list[dict[str, Any]]) -> tuple[str, str]:
    """A field this reader may not search by: a single search then looks in all fields, one of
    several is left out."""
    search, fields = state["search"], state.get("search_field", "")
    allowed = {"", *(item["key"] for item in options)}
    terms = search_terms(state)  # refuses what an address refuses
    if "," not in fields:
        return search, fields if field_of(fields) in allowed else ""
    kept = [term for term in terms if field_of(term[0]) in allowed]
    return "\n".join(text for _, text in kept), ",".join(field for field, _ in kept)


def effective_state(
    declaration: ModelViews, request: Request, state: dict[str, Any]
) -> dict[str, Any]:
    cache: dict[str, Any] = getattr(request, "saved_filter_metadata", {})
    if declaration.model not in cache:
        cache[declaration.model] = trimmed(declaration, request)
        request.saved_filter_metadata = cache  # type: ignore[attr-defined]
    metadata = cache[declaration.model]
    allowed = {node["key"] for node in metadata["filters"]["children"]}
    groups = group_keys(metadata["list"]["group_by"])
    presets = [key for key in state["presets"] if field_of(key) in allowed]
    group = state["group_by"] if state["group_by"] in groups else ""
    ordering = state["ordering"]
    original_domain = state.get("domain", [])
    domain = trim_conditions(original_domain, metadata["list"]["filter_options"])
    search, search_field = _searches(state, metadata["list"]["search_options"])
    if ordering and any(
        not part or part.removeprefix("-") not in declaration.view.ordering_fields
        for part in ordering.split(",")
    ):
        ordering = ""
    dropped = (
        presets != state["presets"]
        or group != state["group_by"]
        or ordering != state["ordering"]
        or domain != original_domain
        or search_field != state.get("search_field", "")
        or search != state["search"]
    )
    return {
        "presets": presets,
        "search": search,
        "ordering": ordering,
        "group_by": group,
        "domain": domain,
        "search_field": search_field,
        "notice": "Some saved choices are unavailable with your access and were left out."
        if dropped
        else "",
    }


class SavedFilterSerializer(serializers.ModelSerializer[SavedFilter]):
    presets = serializers.ListField(child=serializers.CharField(max_length=100), max_length=100)
    can_edit = serializers.SerializerMethodField()
    notice = serializers.CharField(read_only=True)
    domain = serializers.ListField(child=serializers.JSONField(), max_length=100, default=list)

    class Meta:
        model = SavedFilter
        fields = [
            "id",
            "name",
            "model",
            "shared",
            "presets",
            "search",
            "ordering",
            "group_by",
            "can_edit",
            "notice",
            "domain",
            "search_field",
        ]

    @extend_schema_field(serializers.BooleanField())
    def get_can_edit(self, obj: SavedFilter) -> bool:
        request = self.context["request"]
        return self.is_administrator if obj.shared else obj.owner_id == request.user.pk

    @cached_property
    def is_administrator(self) -> bool:
        return IsAdministrator().allows(self.context["request"], self.context["view"])

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        if set(self.initial_data) - set(self.fields):
            raise serializers.ValidationError("Only declared saved-filter choices can be stored.")
        if self.instance and any(
            key in attrs and attrs[key] != getattr(self.instance, key)
            for key in ("model", "shared")
        ):
            raise serializers.ValidationError("The list and sharing choice cannot be changed.")
        key = attrs.get("model", getattr(self.instance, "model", ""))
        declaration = model_for(self.context["request"], key)
        state = {
            name: attrs.get(name, getattr(self.instance, name, default))
            for name, default in (
                ("presets", []),
                ("search", ""),
                ("ordering", ""),
                ("group_by", ""),
                ("domain", []),
                ("search_field", ""),
            )
        }
        if "domain" in attrs:
            from base.view_engine.conditions import filter_options

            validate_conditions(
                attrs["domain"], filter_options(declaration, self.context["request"])
            )
        if (self.instance is None or set(attrs) & set(state)) and effective_state(
            declaration, self.context["request"], state
        )["notice"]:
            raise serializers.ValidationError(
                "Choose filters, grouping and sorting available in this list."
            )
        self._refuse_taken_name(attrs, key)
        return attrs

    def _refuse_taken_name(self, attrs: dict[str, Any], model: str) -> None:
        """As Odoo: one name per list among a person's own favourites, and among the shared ones,
        in any case. A stored double keeps its name, so only a new name is asked.

        shortcut: two saves at the same moment can both pass; a database constraint needs the
        stored doubles renamed first."""
        name = attrs.get("name")
        if name is None or name.casefold() == getattr(self.instance, "name", "").casefold():
            return
        shared = attrs.get("shared", getattr(self.instance, "shared", False))
        taken = SavedFilter.objects.filter(model=model, shared=shared, name__iexact=name)
        if not shared:
            taken = taken.filter(owner=self.context["request"].user)
        if taken.exists():
            raise serializers.ValidationError(
                {
                    "name": [
                        "A shared favourite already has this name."
                        if shared
                        else "You already have a favourite with this name."
                    ]
                }
            )

    def to_representation(self, instance: SavedFilter) -> dict[str, Any]:
        data = super().to_representation(instance)
        data.update(
            effective_state(
                model_for(self.context["request"], instance.model), self.context["request"], data
            )
        )
        return data


def own_and_shared(self: Any, ctx: AuthorityContext) -> QuerySet[SavedFilter]:
    """Per person: the shared filters and one's own; a list is asked for one model (a 404 if the
    person may not open it)."""
    queryset = DeclaredModelViewSet.scoped_queryset(self, ctx)
    if self.action == "list":
        declaration = model_for(self.request, self.request.query_params.get("model", ""))
        queryset = queryset.filter(model=declaration.model)
    return queryset


def get_filter(self: Any) -> SavedFilter:
    obj: SavedFilter = DeclaredModelViewSet.get_object(self)
    model_for(self.request, obj.model)
    return obj


def require_shared_write(self: Any, shared: bool) -> None:
    if shared and not IsAdministrator().has_permission(self.request, self):
        raise PermissionDenied(action_reasons.SHARED_FILTERS)


@idempotent()
def create_filter(self: Any, request: Request, *args: Any, **kwargs: Any) -> Response:
    if isinstance(request.data, dict):
        shared = serializers.BooleanField().run_validation(request.data.get("shared", False))
        require_shared_write(self, shared)
    return mixins.CreateModelMixin.create(self, request, *args, **kwargs)


def update_filter(self: Any, request: Request, *args: Any, **kwargs: Any) -> Response:
    require_shared_write(self, self.get_object().shared)
    return DeclaredModelViewSet.update(self, request, *args, **kwargs)


def perform_create_filter(self: Any, serializer: serializers.BaseSerializer[SavedFilter]) -> None:
    require_shared_write(self, serializer.validated_data.get("shared", False))
    with transaction.atomic():
        obj = serializer.save(owner=self.request.user)
        audit_shared(self, obj, "created")


def perform_update_filter(self: Any, serializer: serializers.BaseSerializer[SavedFilter]) -> None:
    assert serializer.instance is not None
    require_shared_write(self, serializer.instance.shared)
    with transaction.atomic():
        audit_shared(self, serializer.save(), "changed")


def perform_destroy_filter(self: Any, instance: SavedFilter) -> None:
    require_shared_write(self, instance.shared)
    with transaction.atomic():
        audit_shared(self, instance, "deleted")
        instance.delete()


def audit_shared(self: Any, obj: SavedFilter, verb: str) -> None:
    if obj.shared:
        audit.record(
            cast(User, self.request.user),
            f"saved_filter.{verb}",
            obj,
            detail={"model": obj.model, "name": obj.name},
        )


SAVED_FILTER_API = ModelAPI(
    model="accounts.SavedFilter",
    list_serializer=SavedFilterSerializer,
    detail_serializer=SavedFilterSerializer,
    declared=False,
    grouped=False,
    ordering_fields=("id", "name"),
    search_fields=("name",),
)
SavedFilterViewSet = extend_schema_view(
    list=extend_schema(parameters=[OpenApiParameter("model", str, required=True)])
)(
    model_viewset(
        SAVED_FILTER_API,
        standalone=True,
        scoped_queryset=own_and_shared,
        get_object=get_filter,
        create=create_filter,
        update=update_filter,
        perform_create=perform_create_filter,
        perform_update=perform_update_filter,
        perform_destroy=perform_destroy_filter,
    )
)
