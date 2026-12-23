"""Personal navigation state, re-scoped on every read and bounded on every write."""

from typing import Any, cast

from django.db import transaction
from django.http import Http404
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.exceptions import ValidationError
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from base import shell_parts
from base.accounts.idempotency import idempotent
from base.accounts.list_permissions import may_read
from base.accounts.models import InterfacePreference, NavigationEntry, User
from base.tenancy.api import ProjectViewSet
from base.view_engine.registry import declarations
from base.view_engine.trimming import views_offered

LIMIT = 20
THEMES = ["light", "dark", "system"]
COLLECTION_VIEWS = ("card", "list")  # the views a person switches between
TARGETS = {pin.kind: pin for pin in shell_parts.load().pins}  # `PINS` in the modules' `shell.py`


def target(request: Request, kind: str, pk: int) -> dict[str, Any]:
    pin = TARGETS.get(kind)  # None: a stored pin of a module that is not loaded
    if pin is None or not may_read(request, pin.viewset):
        raise Http404
    obj = (
        pin.viewset(request=request, kwargs={}, action="list").get_queryset().filter(pk=pk).first()
    )
    if obj is None:
        raise Http404
    return {"kind": kind, "object_id": pk, "label": obj.name, "route": f"/{pin.route}/{pk}"}


class EntryInputSerializer(serializers.Serializer[Any]):
    kind = serializers.ChoiceField(choices=list(TARGETS))
    object_id = serializers.IntegerField(min_value=1)
    pinned = serializers.BooleanField(required=False)


class EntrySerializer(EntryInputSerializer):
    id = serializers.IntegerField()
    label = serializers.CharField()  # type: ignore[assignment]
    route = serializers.CharField()


class EntryPageSerializer(serializers.Serializer[Any]):
    results = EntrySerializer(many=True)


class NavigationEntriesView(APIView):
    @extend_schema(operation_id="navigation_entries_list", responses=EntryPageSerializer)
    def get(self, request: Request) -> Response:
        rows = NavigationEntry.objects.filter(user=cast(User, request.user)).order_by(
            "-pinned", "-visited_at"
        )
        results = []
        for row in rows:
            try:
                data = target(request, row.kind, row.object_id)
            except Http404:
                continue
            results.append({"id": row.pk, "pinned": row.pinned, **data})
        return Response({"results": results}, headers={"Cache-Control": "no-store"})

    @extend_schema(request=EntryInputSerializer, responses=EntrySerializer)
    @idempotent()
    def post(self, request: Request) -> Response:
        serializer = EntryInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        data = target(request, values["kind"], values["object_id"])
        with transaction.atomic():
            user = User.objects.select_for_update().get(pk=cast(User, request.user).pk)
            rows = NavigationEntry.objects.filter(user=user)
            existing = rows.filter(kind=values["kind"], object_id=values["object_id"]).first()
            if values.get("pinned") and not (existing and existing.pinned):
                if rows.filter(pinned=True).count() >= LIMIT:
                    for saved in rows.filter(pinned=True):
                        try:
                            target(request, saved.kind, saved.object_id)
                        except Http404:
                            saved.delete()
                if rows.filter(pinned=True).count() >= LIMIT:
                    raise ValidationError({"pinned": f"Keep at most {LIMIT} pinned items."})
            row, _ = NavigationEntry.objects.update_or_create(
                user=user,
                kind=values["kind"],
                object_id=values["object_id"],
                defaults={"pinned": values["pinned"]} if "pinned" in values else {},
            )
            old = list(
                rows.filter(pinned=False)
                .order_by("-visited_at")
                .values_list("pk", flat=True)[LIMIT:]
            )
            rows.filter(pk__in=old).delete()
        return Response({"id": row.pk, "pinned": row.pinned, **data})


class NavigationEntryView(APIView):
    def owned(self, request: Request, pk: int) -> NavigationEntry:
        row = NavigationEntry.objects.filter(pk=pk, user=cast(User, request.user)).first()
        if row is None:
            raise Http404
        target(request, row.kind, row.object_id)
        return row

    @extend_schema(responses={200: EntrySerializer, 404: None})
    def get(self, request: Request, pk: int) -> Response:
        row = self.owned(request, pk)
        return Response(
            {"id": row.pk, "pinned": row.pinned, **target(request, row.kind, row.object_id)}
        )

    @extend_schema(responses={204: None})
    def delete(self, request: Request, pk: int) -> Response:
        self.owned(request, pk).delete()
        return Response(status=204)


class InterfaceSerializer(serializers.Serializer[Any]):
    start_page = serializers.ChoiceField(choices=["attention", "projects", "project"])
    start_project = serializers.IntegerField(min_value=1, allow_null=True)
    action_views = serializers.DictField(child=serializers.CharField())
    theme = serializers.ChoiceField(choices=THEMES)

    def validate_action_views(self, chosen: dict[str, str]) -> dict[str, str]:
        request = self.context["request"]
        by_route = {d.route: d for d in declarations().values()}
        for route, view in chosen.items():
            offered = views_offered(by_route[route], request) if route in by_route else ()
            if view not in COLLECTION_VIEWS or view not in offered:
                raise ValidationError(f"{route} does not offer the {view} view.")
        return chosen


class InterfacePreferencesView(APIView):
    @extend_schema(responses=InterfaceSerializer)
    def get(self, request: Request) -> Response:
        row = InterfacePreference.objects.filter(user=cast(User, request.user)).first()
        data: dict[str, Any] = dict(
            InterfaceSerializer(row).data
            if row
            else {
                "start_page": "attention",
                "start_project": None,
                "action_views": {},
                "theme": "system",
            }
        )
        data = dict(data)
        if data["start_page"] == "project":
            try:
                target(request, "project", data["start_project"])
                if not NavigationEntry.objects.filter(
                    user=cast(User, request.user),
                    kind="project",
                    object_id=data["start_project"],
                    pinned=True,
                ).exists():
                    raise Http404
            except Http404:
                data.update(start_page="attention", start_project=None)
        if data["start_page"] == "projects" and not may_read(request, ProjectViewSet):
            data["start_page"] = "attention"
        return Response(data, headers={"Cache-Control": "no-store"})

    @extend_schema(request=InterfaceSerializer, responses=InterfaceSerializer)
    @transaction.atomic
    def patch(self, request: Request) -> Response:
        User.objects.select_for_update().get(pk=cast(User, request.user).pk)
        current = self.get(request).data
        serializer = InterfaceSerializer(
            data=request.data, partial=True, context={"request": request}
        )
        serializer.is_valid(raise_exception=True)
        values = {**current, **serializer.validated_data}
        values["action_views"] = {
            **current["action_views"],
            **serializer.validated_data.get("action_views", {}),
        }
        if values["start_page"] == "project":
            pk = values["start_project"]
            if (
                not pk
                or not NavigationEntry.objects.filter(
                    user=cast(User, request.user), kind="project", object_id=pk, pinned=True
                ).exists()
            ):
                raise ValidationError({"start_project": "Choose one of your pinned projects."})
            target(request, "project", pk)
        else:
            values["start_project"] = None
        if values["start_page"] == "projects" and not may_read(request, ProjectViewSet):
            raise Http404
        InterfacePreference.objects.update_or_create(user=cast(User, request.user), defaults=values)
        return self.get(request)
