"""Scans, resources, relations and drift proposals under /api/v1/.

Scans are the product of a host operation, so they follow `discover_hosts`. Inventory follows
`view_inventory` and the caller's grants (`visibility.py`). Starting a scan is an operation
(`host.discover` on a host target), not a route here. Adoption (accept, edit, reject, unadopt a
resource; accept or reject a drift proposal; the guided list-level actions) follows
`adopt_inventory` (`adoption.py`): each is a declared action of its model on the generic API
(decisions 0153, 0154), with the check first and the service re-checking in the adopter's scope.
"""

from collections.abc import Callable
from typing import Any

from django.db.models import Count, IntegerField, OuterRef, Prefetch, QuerySet, Subquery
from django.db.models.functions import Coalesce
from django.utils import timezone
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from rest_framework.request import Request
from rest_framework.response import Response

from base.accounts import action_reasons as reasons
from base.accounts import permission_keys
from base.accounts.action_serializers import ActionSerializer, actions
from base.accounts.authority import CAPABILITY_LEVELS, AuthorityContext
from base.accounts.scoping import authority_of
from base.audit.redaction import scrub_error_text
from base.view_engine.model_api import ModelAction, ModelAPI, model_viewset
from discovery import adoption, visibility
from discovery import guided as guided_adoption
from discovery.capabilities import capabilities
from discovery.guided_api import run_service
from discovery.models import DriftProposal, Relation, Resource, Scan
from discovery.observation import observation, with_observation
from discovery.permission_keys import ADOPT_INVENTORY
from discovery.read_serializers import (
    ObservationSerializer,
    ResourceStatusSerializer,
    resource_status,
)
from discovery.resource_fields import ResourceListSerializer, ResourceWorkspaceFields
from fleet.permission_keys import DISCOVER_HOSTS


class ScanSerializer(ActionSerializer[Scan]):
    partial_inventory = serializers.BooleanField(source="partial", read_only=True)
    host_name = serializers.CharField(source="host.name", read_only=True, required=False)
    landing = serializers.SerializerMethodField()

    @extend_schema_field(serializers.CharField(allow_null=True))
    def get_landing(self, obj: Scan) -> str | None:
        """The server workspace, for whoever started the host's only completed scan (0110)."""
        if (
            obj.state == Scan.State.SUCCEEDED
            and obj.operation.principal_id == self.context["request"].user.pk
        ):
            # ScanViewSet annotates the count, so a list costs no query per row
            if getattr(obj, "succeeded_scans_count", 0) == 1:
                return f"/hosts/{obj.host_id}?view=workspace"
        return None

    def to_representation(self, instance: Scan) -> dict[str, Any]:
        data = super().to_representation(instance)
        if data.get("reason"):  # a row stored before texts were masked
            data["reason"] = scrub_error_text(data["reason"])
        return data

    class Meta:
        model = Scan
        fields = [
            "id", "operation", "host", "state", "reason", "partial_inventory", "probes", "jobs",
            "summary", "started_at", "finished_at", "host_name", "landing", "actions",
        ]  # fmt: skip
        read_only_fields = fields


class ResourceSerializer(ResourceWorkspaceFields, ActionSerializer[Resource]):
    def visible_fields(self) -> set[str]:
        # Server names are the discoverers': search and grouping read this, not only the row.
        fields = super().visible_fields()
        return fields if self.authority.holds(DISCOVER_HOSTS, "all") else fields - {"host_name"}

    def get_actions(self, obj: Resource) -> dict[str, dict[str, Any]]:
        ctx = self.context["adopt_ctx"]
        return actions(
            adopt=adoption.check_adopt(ctx, obj),
            edit=adoption.check_edit(ctx, obj),
            reject=adoption.check_reject(ctx, obj),
            unadopt=adoption.check_unadopt(ctx, obj),
        )

    host_name = serializers.CharField(source="host.name", read_only=True, required=False)
    also_serves_outside_scope = serializers.BooleanField(read_only=True, required=False)
    scan = serializers.IntegerField(source="last_scan_id", read_only=True)
    attributes = serializers.SerializerMethodField()  # a runtime's dbfilter names other clients
    derived = serializers.SerializerMethodField()  # a shared runtime shows only the caller's part
    capabilities = serializers.SerializerMethodField()  # computed on read (decision 0057)
    observation = serializers.SerializerMethodField()
    status = serializers.SerializerMethodField()

    @extend_schema_field(ObservationSerializer)
    def get_observation(self, obj: Resource) -> dict[str, Any]:
        return dict(ObservationSerializer(observation([obj])).data)

    @extend_schema_field(ResourceStatusSerializer)
    def get_status(self, obj: Resource) -> dict[str, str]:
        return resource_status(obj)

    class Meta:
        model = Resource
        fields = [
            "id", "kind", "flavor", "identity", "name", "host", "state", "attributes", "status",
            "evidence", "derived", "corrections", "capabilities", "environment", "first_seen",
            "last_seen", "scan", "host_name", "also_serves_outside_scope", "actions", "observation",
            "kind_label", "state_label", "workspace_group", "workspace_rank", "isolation_label",
            "members", "environment_link", "looks_like", "workspace_route",
        ]  # fmt: skip
        read_only_fields = fields
        list_serializer_class = ResourceListSerializer

    def to_representation(self, instance: Resource) -> dict[str, Any]:
        data = super().to_representation(instance)
        ctx = self.context["ctx"]
        if instance.kind == Resource.Kind.RUNTIME and not ctx.is_administrator:
            data["also_serves_outside_scope"] = any(
                entry["environment"] not in ctx.environment_ids
                for entry in instance.derived.get("scope", [])
                if entry["environment"] is not None
            )
        return data

    def get_attributes(self, obj: Resource) -> dict[str, Any]:
        return visibility.attributes_for(self.context["ctx"], obj)

    def get_derived(self, obj: Resource) -> dict[str, Any]:
        return visibility.derived_for(self.context["ctx"], obj)

    def get_capabilities(self, obj: Resource) -> dict[str, Any]:
        return capabilities(obj, timezone.now(), in_a_list=self.parent is not None)


class ResourceDetailSerializer(ResourceSerializer):
    """The page of one resource. It is a class of its own so that what only the page shows (its
    logs, whether its chatter is open, the fields a module adds with `detail_only`) is not worked
    out for every row of a list."""


class RelationSerializer(ActionSerializer[Relation]):
    class Meta:
        model = Relation
        fields = ["id", "kind", "source", "target", "basis", "last_scan", "actions"]
        read_only_fields = fields


class ProposalSerializer(ActionSerializer[DriftProposal]):
    def get_actions(self, obj: DriftProposal) -> dict[str, dict[str, Any]]:
        ctx = self.context["adopt_ctx"]
        return actions(
            accept=adoption.check_accept_proposal(ctx, obj),
            reject=adoption.check_reject_proposal(ctx, obj),
        )

    class Meta:
        model = DriftProposal
        fields = [
            "id",
            "resource",
            "scan",
            "changes",
            "state",
            "created_at",
            "resolved_at",
            "actions",
        ]
        read_only_fields = fields


def adopt_authority(request: Request) -> AuthorityContext:
    """The caller's adoption authority (`adoption.adopt_context`)."""
    return authority_of(request, ADOPT_INVENTORY, CAPABILITY_LEVELS)


def adopter(ctx: AuthorityContext) -> AuthorityContext:
    return adoption.adopt_context(ctx.user())


def inventory_context(request: Request, ctx: AuthorityContext) -> dict[str, Any]:
    return {"ctx": ctx, "adopt_ctx": adopt_authority(request)}


def shaped(
    shape: Callable[[QuerySet[Any], AuthorityContext], QuerySet[Any]],
) -> dict[str, Any]:
    """Members of a viewset whose rows carry what the caller may adopt (`adoption_visible`)."""

    def scoped_queryset(self: Any, ctx: AuthorityContext) -> QuerySet[Any]:
        return shape(self.api.scope(ctx), self.adoption_authority)

    return {
        "adoption_authority": property(lambda self: adopt_authority(self.request)),
        "scoped_queryset": scoped_queryset,
    }


# Inventory is read through `view_inventory`, with the adoption authority beside it in the context.
INVENTORY: dict[str, Any] = {
    "capability": permission_keys.VIEW_INVENTORY,
    "context": inventory_context,
    "declared": False,
    "read_only": True,
}


def scan_shape(rows: QuerySet[Scan], ctx: AuthorityContext, action: str | None) -> QuerySet[Scan]:
    succeeded = (
        Scan.objects.filter(host_id=OuterRef("host_id"), state=Scan.State.SUCCEEDED)
        .order_by()
        .values("host_id")
        .annotate(total=Count("pk"))
        .values("total")[:1]
    )
    return (
        rows.select_related("host", "operation")
        .annotate(
            succeeded_scans_count=Coalesce(Subquery(succeeded, output_field=IntegerField()), 0)
        )
        .order_by("-id")
    )


SCAN_API = ModelAPI(
    model="discovery.Scan",
    prepare=scan_shape,
    list_serializer=ScanSerializer,
    detail_serializer=ScanSerializer,
    read_only=True,
    declared=False,
    grouped=False,
    filter_params={"host": "host_id"},
    filter_text={"state": "state"},
    ordering=("-id",),
    ordering_fields=("id", "state", "started_at", "host_id"),
    # not "reason": it is masked when read, and a search would still match the stored text
    search_fields=("state",),
)
ScanViewSet = model_viewset(SCAN_API, standalone=True)


class AdoptionBody(serializers.Serializer[Any]):
    """`environment` is an id; `corrections` (a runtime's version and edition) is host-level, so
    only an administrator may send it. The service owns the wording of its own 400s."""

    environment = serializers.JSONField(required=False, allow_null=True)
    corrections = serializers.JSONField(required=False, allow_null=True)

    def visible_fields(self) -> set[str]:
        administrator = authority_of(self.context["request"]).is_administrator
        return {"environment", "corrections"} if administrator else {"environment"}


class GuidedBody(serializers.Serializer[Any]):
    resources = serializers.JSONField(required=False, allow_null=True)
    environment = serializers.JSONField(required=False, allow_null=True)
    acknowledge = serializers.JSONField(required=False, allow_null=True)


def change(verb: str) -> Callable[[Request, Any, dict[str, Any]], dict[str, Any]]:
    def run(request: Request, resource: Resource, data: dict[str, Any]) -> dict[str, Any]:
        changed = run_service(
            lambda: adoption.change_resource(request.user, resource.pk, verb, data)
        )
        ctx = adopt_authority(request)
        context = {"request": request, "ctx": ctx, "adopt_ctx": ctx}
        return dict(ResourceDetailSerializer(changed, context=context).data)

    return run


def resource_action(
    verb: str, check: Callable[[AuthorityContext, Resource], str | None], body: bool
) -> ModelAction:
    return ModelAction(
        key=verb,
        check=lambda ctx, resource: check(adopter(ctx), resource),
        run=change(verb),
        arguments=AdoptionBody if body else None,
    )


def check_may_adopt(ctx: AuthorityContext, obj: Any) -> str | None:
    return None if adoption.may_adopt(adopter(ctx)) else reasons.ADOPTION


def guided(commit: bool) -> Callable[[Request, Any, dict[str, Any]], dict[str, Any]]:
    return lambda request, obj, data: run_service(
        lambda: guided_adoption.run(request, data, commit=commit)
    )


def run_related(request: Request, obj: Any, data: dict[str, Any]) -> Response:
    raw = request.query_params.get("resources", "")
    numbers = [int(x) for x in raw.split(",") if x.isdigit()]
    if not numbers:
        return Response([])
    ids = run_service(lambda: guided_adoption.resource_ids(numbers))
    return Response(guided_adoption.related(request, ids))


def resource_shape(found: QuerySet[Resource], adopt: AuthorityContext) -> QuerySet[Resource]:
    return (
        with_observation(adoption.with_action_visibility(found, adopt))
        .select_related("host")
        .order_by("id")
    )


RESOURCE_API = ModelAPI(
    model="discovery.Resource",
    no_new="Resources are found when a server is scanned.",
    list_serializer=ResourceSerializer,
    detail_serializer=ResourceDetailSerializer,
    actions=(
        resource_action("accept", adoption.check_adopt, True),
        resource_action("edit", adoption.check_edit, True),
        resource_action("reject", adoption.check_reject, False),
        resource_action("unadopt", adoption.check_unadopt, False),
        ModelAction(
            key="adoption-preview",
            check=check_may_adopt,
            run=guided(False),
            detail=False,
            arguments=GuidedBody,
        ),
        ModelAction(
            key="adopt-many",
            check=check_may_adopt,
            run=guided(True),
            detail=False,
            arguments=GuidedBody,
        ),
        ModelAction(
            key="adoption-related",
            check=check_may_adopt,
            run=run_related,
            detail=False,
            method="get",
        ),
    ),
    grouped=False,
    filter_params={"host": "host_id", "environment": "environment_id"},
    filter_text={"kind": "kind", "state": "state"},
    ordering_fields=("id", "name", "kind", "state", "first_seen"),
    search_fields=("name", "identity", "kind", "flavor", "host__name"),
    **INVENTORY,
)
ResourceViewSet = model_viewset(RESOURCE_API, **shaped(resource_shape))


RELATION_API = ModelAPI(
    model="discovery.Relation",
    list_serializer=RelationSerializer,
    detail_serializer=RelationSerializer,
    list_only=True,
    grouped=False,
    filter_params={"source": "source_id", "target": "target_id"},
    filter_text={"kind": "kind"},
    ordering_fields=("id", "kind", "source_id", "target_id"),
    search_fields=("kind", "basis"),
    **INVENTORY,
)
RelationViewSet = model_viewset(RELATION_API, standalone=True)


def proposal_shape(
    rows: QuerySet[DriftProposal], adopt: AuthorityContext
) -> QuerySet[DriftProposal]:
    return rows.prefetch_related(
        Prefetch(
            "resource",
            queryset=adoption.with_action_visibility(
                Resource.objects.select_related("environment"), adopt
            ),
        )
    ).order_by("id")


def resolve(accept: bool) -> Callable[[Request, Any, dict[str, Any]], dict[str, Any]]:
    def run(request: Request, proposal: DriftProposal, data: dict[str, Any]) -> dict[str, Any]:
        resolved = run_service(lambda: adoption.resolve_proposal(request.user, proposal.pk, accept))
        ctx = adopt_authority(request)
        context = {"request": request, "ctx": ctx, "adopt_ctx": ctx}
        return dict(ProposalSerializer(resolved, context=context).data)

    return run


PROPOSAL_API = ModelAPI(
    model="discovery.DriftProposal",
    list_serializer=ProposalSerializer,
    detail_serializer=ProposalSerializer,
    list_only=True,
    actions=(
        ModelAction(
            key="accept",
            check=lambda ctx, p: adoption.check_accept_proposal(adopter(ctx), p),
            run=resolve(True),
        ),
        ModelAction(
            key="reject",
            check=lambda ctx, p: adoption.check_reject_proposal(adopter(ctx), p),
            run=resolve(False),
        ),
    ),
    grouped=False,
    filter_params={"resource": "resource_id"},
    filter_text={"state": "state"},
    ordering_fields=("id", "state", "created_at", "resource_id"),
    search_fields=("state",),
    **INVENTORY,
)
ProposalViewSet = model_viewset(PROPOSAL_API, standalone=True, **shaped(proposal_shape))
