"""Fixed read contracts for inventory; raw probe status never becomes an API shape."""

from typing import Any

from rest_framework import serializers

from discovery.models import Resource
from discovery.observation import FRESHNESS


class ObservationSerializer(serializers.Serializer[Any]):
    observed_at = serializers.DateTimeField(allow_null=True)
    freshness = serializers.ChoiceField(choices=FRESHNESS)
    complete = serializers.BooleanField()


RESOURCE_STATES = ("running", "stopped", "failed", "unknown")


class ResourceStatusSerializer(serializers.Serializer[Any]):
    state = serializers.ChoiceField(choices=RESOURCE_STATES)
    summary = serializers.CharField()


def resource_status(resource: Resource) -> dict[str, str]:
    raw = resource.status
    state = raw.get("state") or raw.get("active_state")
    if resource.state == "gone":
        return {"state": "unknown", "summary": "No longer found on the host."}
    if state in ("running", "active"):
        return {"state": "running", "summary": "Running."}
    if state in ("exited", "stopped", "inactive", "dead"):
        return {"state": "stopped", "summary": "Stopped."}
    if state in ("failed", "unhealthy"):
        return {"state": "failed", "summary": "Failed. Check the runtime."}
    return {"state": "unknown", "summary": "Not checked yet."}
