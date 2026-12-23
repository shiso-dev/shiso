"""What discovery adds to the models of the modules it depends on (decision 0163)."""

import uuid
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from django.db import models
from django.db.models import Count, Min, QuerySet
from rest_framework.request import Request

from base.accounts import permission_keys
from base.accounts.authority import AuthorityContext
from base.accounts.scoping import authority_of
from base.inheritance import Extends, compute, computed
from base.tenancy.models import Client, Environment
from discovery import capabilities, visibility, workspace
from discovery import observation as observed
from discovery.host_clients import with_client_summary
from discovery.models import DriftProposal, Resource, Scan
from discovery.read_serializers import ObservationSerializer
from fleet.agents.models import Host
from fleet.operations.models import Operation
from fleet.permission_keys import DISCOVER_HOSTS

SUMMARY = {
    "type": "object",
    "required": ["runtime", "databases", "observation", "latest_operation"],
    "properties": {
        "runtime": {
            "type": "object",
            "nullable": True,
            "properties": {
                "version": {"type": "string"},
                "edition": {"type": "string"},
                "id": {"type": "integer"},
                "name": {"type": "string"},
                "host": {"type": "integer"},
                "host_name": {"type": "string"},
            },
            "required": ["version", "edition"],
        },
        "databases": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "name": {"type": "string"},
                    "host": {"type": "integer"},
                },
                "required": ["id", "name"],
            },
        },
        "observation": {"$ref": "#/components/schemas/Observation"},
        "latest_operation": {
            "allOf": [{"$ref": "#/components/schemas/Operation"}],
            "nullable": True,
        },
    },
}
SHARING = {"type": "string", "nullable": True}
SHARING_RESOURCES = {
    "type": "array",
    "nullable": True,
    "items": {
        "type": "object",
        "properties": {
            "type": {"type": "string"},
            "id": {"type": "integer"},
            "name": {"type": "string"},
            "host": {"type": "integer"},
        },
        "required": ["type", "id", "name", "host"],
    },
}


def observation_data(
    resources: list[Any], sampled: Mapping[int, datetime] | None = None
) -> dict[str, Any]:
    return dict(ObservationSerializer(observed.observation(resources, sampled=sampled)).data)


class ProjectDiscovery(Extends):
    """The project card counts its environments by how fresh their last check is."""

    _inherit = "tenancy.Project"
    status_look = {"environment_statuses": Resource.status_look["observation"]}


class EnvironmentDiscovery(Extends):
    _inherit = "tenancy.Environment"
    status_look = {
        "observation": Resource.status_look["observation"],
        "runtime_sharing": workspace.ISOLATION_LOOK,
        "server_sharing": workspace.ISOLATION_LOOK,
    }

    @computed(schema={"$ref": "#/components/schemas/Observation"})
    def observation(cls, records: Sequence[Environment], request: Request) -> dict[Any, Any]:
        """When each environment was last checked, from the resources adopted into it."""
        resources = observed.environment_resources([env.pk for env in records])
        sampled = observed.sampled_for([r for rows in resources.values() for r in rows])
        return {env.pk: observation_data(resources[env.pk], sampled) for env in records}

    @computed(schema=SUMMARY, detail_only=True)
    def summary(cls, records: Sequence[Environment], request: Request) -> dict[Any, Any]:
        """The runtime, databases, observation and newest operation the environment page shows."""
        ctx = authority_of(request)
        resources = observed.environment_resources([env.pk for env in records])
        sampled = observed.sampled_for([r for rows in resources.values() for r in rows])
        permitted = set(
            visibility.visible_resources(cls._inventory(request))
            .filter(pk__in=[r.pk for rs in resources.values() for r in rs])
            .values_list("pk", flat=True)
        )
        return {
            env.pk: cls._summary(env, resources[env.pk], permitted, ctx, request, sampled)
            for env in records
        }

    @computed(schema=SHARING, detail_only=True)
    def runtime_sharing(cls, records: Sequence[Environment], request: Request) -> dict[Any, Any]:
        """How the environment's Odoo service is shared, as the caller may see it."""
        return cls._sharing(records, request, "runtime_sharing")

    @computed(schema=SHARING, detail_only=True)
    def server_sharing(cls, records: Sequence[Environment], request: Request) -> dict[Any, Any]:
        """How the environment's PostgreSQL server is shared, as the caller may see it."""
        return cls._sharing(records, request, "server_sharing")

    @computed(schema=SHARING_RESOURCES, detail_only=True)
    def sharing_resources(cls, records: Sequence[Environment], request: Request) -> dict[Any, Any]:
        """Link targets to the resources the sharing words name."""
        return cls._sharing(records, request, "sharing_resources")

    @classmethod
    def statuses(cls, records: Sequence[Environment], request: Request) -> dict[int, str]:
        """The freshness of the last check, on the card of the project."""
        observations = compute(records, request, "observation")["observation"]
        known: dict[int, str] = super().statuses(records, request)  # type: ignore[misc]
        return known | {pk: seen["freshness"] for pk, seen in observations.items()}

    @staticmethod
    def _inventory(request: Request) -> AuthorityContext:
        return AuthorityContext.for_user(request.user, permission_keys.VIEW_INVENTORY)

    @classmethod
    def _sharing(cls, records: Sequence[Environment], request: Request, key: str) -> dict[Any, Any]:
        resources = observed.environment_resources([env.pk for env in records])
        visible = visibility.visible_resources(cls._inventory(request))
        return {
            env.pk: workspace.environment_sharing(resources[env.pk], visible)[key]
            for env in records
        }

    @staticmethod
    def _summary(
        env: Environment,
        resources: list[Any],
        permitted: set[int],
        ctx: AuthorityContext,
        request: Request,
        sampled: Mapping[int, datetime],
    ) -> dict[str, Any]:
        runtimes = sorted(
            (r for r in resources if r.kind == "runtime" and r.pk in permitted),
            key=lambda r: r.pk,
        )
        runtime: dict[str, Any] | None = None
        if runtimes:
            resource = runtimes[0]
            runtime = {
                "version": capabilities.effective_value(resource, "version"),
                "edition": capabilities.effective_value(resource, "edition"),
            }
            runtime.update(id=resource.pk, name=resource.name)
            if ctx.holds(DISCOVER_HOSTS, "all"):
                runtime.update(host=resource.host_id, host_name=resource.host.name)
        databases = [
            {
                "id": r.pk,
                "name": r.name,
                **({"host": r.host_id} if ctx.holds(DISCOVER_HOSTS, "all") else {}),
            }
            for r in sorted(resources, key=lambda r: r.pk)  # a stable order, not the query's
            if r.kind == "database" and r.pk in permitted
        ]
        from fleet.operations.latest import latest_operation_for  # api of fleet, not at start

        return {
            "runtime": runtime,
            "databases": databases,
            "observation": observation_data(resources, sampled),
            "latest_operation": latest_operation_for(env, ctx, {"request": request}),
        }


class ClientDiscovery(Extends):
    _inherit = "tenancy.Client"

    @classmethod
    def attention_count(cls, records: Sequence[Client], request: Request) -> dict[int, int]:
        from discovery.attention import attention_clients

        counts: dict[int, int] = super().attention_count(records, request)  # type: ignore[misc]
        for client in attention_clients(request):
            if client in counts:
                counts[client] += 1
        return counts


class OperationDiscovery(Extends):
    _inherit = "operations.Operation"

    def audit_targets(self) -> list[tuple[str, list[str]]]:
        scans = Scan.objects.filter(operation_id=self.pk).values_list("pk", flat=True)
        return [*super().audit_targets(), ("discovery.scan", [str(pk) for pk in scans])]  # type: ignore[misc]

    @classmethod
    def retention_holds(cls) -> QuerySet[Operation]:
        """Also the operations whose scan the inventory still references."""
        from discovery.retention import referenced_scans

        held = Operation.objects.filter(pk__in=referenced_scans().values("operation_id"))
        return super().retention_holds() | held  # type: ignore[misc,no-any-return]

    @classmethod
    def with_own_period(cls) -> QuerySet[Operation]:
        from discovery.retention import rescans

        return super().with_own_period() | rescans()  # type: ignore[misc,no-any-return]

    @classmethod
    def delete_children(cls, ids: Sequence[uuid.UUID]) -> Counter[str]:
        """Also their scans; a settled proposal lets go of its scan first and keeps its summary."""
        from base.retention import delete_protected

        counts: Counter[str] = super().delete_children(ids)  # type: ignore[misc]
        DriftProposal.objects.filter(scan__operation_id__in=ids).exclude(
            state=DriftProposal.State.OPEN
        ).update(scan=None)
        counts["scans"] = delete_protected(Scan.objects.filter(operation_id__in=ids))
        return counts


class HostDiscovery(Extends):
    _inherit = "agents.Host"

    @classmethod
    def shape(cls, hosts: QuerySet[Host], ctx: AuthorityContext) -> QuerySet[Host]:
        return with_client_summary(super().shape(hosts, ctx), ctx)  # type: ignore[misc]

    @computed(
        store=True,
        groups="administrator",
        depends=["resources.environment.client"],
        field=models.IntegerField(null=True),
    )
    def compute_sole_client(cls, records: Sequence[Host], request: None) -> dict[Any, Any]:
        """The one client every adopted resource on the server belongs to; none if no resource
        is adopted or if several clients are behind it."""
        counts = cls._client_counts(records)
        return {host.pk: client if count == 1 else None for host, (client, count) in counts}

    @computed(
        store=True,
        groups="administrator",
        depends=["resources.environment.client"],
        field=models.PositiveIntegerField(default=0),
    )
    def compute_client_count(cls, records: Sequence[Host], request: None) -> dict[Any, Any]:
        """How many clients have an adopted resource on the server."""
        return {host.pk: count for host, (_, count) in cls._client_counts(records)}

    @staticmethod
    def _client_counts(records: Sequence[Host]) -> list[tuple[Host, tuple[int | None, int]]]:
        rows = (
            Resource.objects.filter(host__in=records, environment__isnull=False)
            .order_by()
            .values("host")
            .annotate(
                first=Min("environment__client"), n=Count("environment__client", distinct=True)
            )
        )
        found = {row["host"]: (row["first"], row["n"]) for row in rows}
        return [(host, found.get(host.pk, (None, 0))) for host in records]

    @computed(schema={"type": "boolean"})
    def scanned(cls, records: Sequence[Host], request: Request) -> dict[Any, Any]:
        """Whether a scan has finished on the server; an unscanned one's workspace offers a scan."""
        done = set(
            Scan.objects.filter(host__in=records, state=Scan.State.SUCCEEDED).values_list(
                "host_id", flat=True
            )
        )
        return {host.pk: host.pk in done for host in records}
