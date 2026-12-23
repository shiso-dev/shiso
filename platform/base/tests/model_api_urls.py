"""Test-only routes: a Project API that also declares actions, and an append-only twin."""

from dataclasses import replace
from typing import Any

from django.urls import include, path
from rest_framework import serializers

from base.accounts import action_reasons as reasons
from base.tenancy.api import PROJECT_API
from base.tracking import track
from base.view_engine.model_api import ModelAction, model_routes, model_viewset


class RenameArguments(serializers.Serializer[Any]):
    name = serializers.CharField()


def check_rename(ctx, obj):
    if not ctx.is_administrator:
        return reasons.ADMINISTRATOR
    return "Locked projects cannot be renamed." if obj.name == "locked" else None


def run_rename(request, obj, data):
    obj.name = data["name"]
    obj.save()
    track(obj, request.user)
    return {"renamed": obj.pk}


def check_sweep(ctx, obj):
    return None if ctx.is_administrator else reasons.ADMINISTRATOR


def run_sweep(request, obj, data):
    return {"swept": True}


ACTIONS = (
    ModelAction(key="rename", check=check_rename, run=run_rename, arguments=RenameArguments),
    ModelAction(key="sweep", check=check_sweep, run=run_sweep, detail=False),
)
ACTION_VIEW = model_viewset(replace(PROJECT_API, actions=ACTIONS, grouped=False))
APPEND_ONLY_VIEW = model_viewset(replace(PROJECT_API, append_only="kept as history", grouped=False))

urlpatterns = [*model_routes(ACTION_VIEW), path("", include("shiso.urls"))]
append_only_urlpatterns = [*model_routes(APPEND_ONLY_VIEW), path("", include("shiso.urls"))]
