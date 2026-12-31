"""Deployments on the generic model API. Who sees one is the record rule of
`security/deploy_deployment_security.xml`; whether a person may check or tick is the right to
deploy, asked by the operation (`fleet.operations.services.holds_capability`). A request brings a
commit, an environment and ticks by name, never content."""

import uuid
from typing import Any

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema, extend_schema_field
from rest_framework import serializers, status
from rest_framework.exceptions import ValidationError
from rest_framework.request import Request
from rest_framework.response import Response

from base.accounts import action_reasons as reasons
from base.accounts.action_serializers import ActionSerializer
from base.accounts.authority import AuthorityContext, visible_environments
from base.accounts.idempotency import idempotent
from base.accounts.models import User
from base.accounts.permission_keys import DEPLOY_NONPROD
from base.accounts.scoping import Conflict, authority_of
from base.audit import services as audit
from base.tenancy.models import Environment
from base.view_engine import access
from base.view_engine.model_api import ModelAction, ModelAPI, model_viewset
from deploy import planning
from deploy.actions import ACTION, CHECK
from deploy.models import Deployment
from fleet.operations import services as operations
from source.models import Commit, Repository

BUSY = "A check of this deployment is under way."
NO_PLAN = "There is no plan yet. Check first."
FAILED_CHECK = "The last check failed. Check again first."
DENIED = "operation.create_denied"


def _targets(environment_id: int) -> list[dict[str, Any]]:
    return [{"type": "environment", "id": environment_id}]


def _check(user: User, deployment: Deployment) -> None:
    operations.create_operation(
        user,
        action_type=CHECK,
        action_version=1,
        targets=_targets(deployment.environment_id),
        arguments={"deployment": deployment.pk},
        idempotency_key=f"{CHECK}:{uuid.uuid4().hex}",
    )


@audit.audit_denial("operation.create_denied", "operations.operation")
def _start(principal: User, environment: Environment, commit: Commit) -> Deployment:
    """The deployment and its first check, or neither."""
    with transaction.atomic():
        deployment = Deployment.objects.create(
            environment=environment,
            commit=commit,
            commit_number=commit.number,
            commit_title=commit.title,
            requested_by=principal,
        )
        _check(principal, deployment)
    return deployment


class NewDeploymentSerializer(serializers.Serializer[Any]):
    environment = serializers.IntegerField(min_value=1, max_value=2**63 - 1)
    commit = serializers.IntegerField(min_value=1, max_value=2**63 - 1)


class TickSerializer(serializers.Serializer[Any]):
    modules = serializers.DictField(child=serializers.BooleanField(), required=False)
    folders = serializers.DictField(child=serializers.BooleanField(), required=False)
    all_modules = serializers.BooleanField(required=False)


class DeploymentSerializer(ActionSerializer[Deployment]):
    environment_name = serializers.CharField(source="environment.name", read_only=True)
    project = serializers.IntegerField(source="environment.project_id", read_only=True)
    client = serializers.IntegerField(source="environment.client_id", read_only=True)
    state_label = serializers.CharField(source="get_state_display", read_only=True)
    requested_by_name = serializers.CharField(
        source="requested_by.username", read_only=True, allow_null=True, default=None
    )

    class Meta:
        model = Deployment
        fields = [
            "id", "environment", "environment_name", "project", "client", "commit",
            "commit_number", "commit_title", "state", "state_label", "failure", "plan_version",
            "operation", "requested_by_name", "created_at", "checked_at", "actions",
        ]  # fmt: skip
        read_only_fields = fields

    def get_actions(self, obj: Deployment) -> dict[str, dict[str, Any]]:
        return {}


class DeploymentDetailSerializer(DeploymentSerializer):
    plan = serializers.SerializerMethodField()

    class Meta(DeploymentSerializer.Meta):
        fields = [*DeploymentSerializer.Meta.fields, "plan"]
        read_only_fields = fields

    @extend_schema_field({"type": "object", "nullable": True, "additionalProperties": True})
    def get_plan(self, obj: Deployment) -> dict[str, Any] | None:
        """`planning.present`, with the other environments this Odoo's code reaches: named as far
        as the reader may see them now, else counted."""
        if not obj.plan_version:
            return None
        server = obj.plan["server"]
        seen = visible_environments(self.authority).filter(pk__in=server["shared"])
        named = list(seen.order_by("name").values_list("name", flat=True))
        shared = {
            "named": named,
            "hidden": len(server["shared"]) - len(named),
            "unassigned": server["unassigned"],
        }
        return {**planning.present(obj.plan, obj.ticks), "shared": shared}


@idempotent()
def create_deployment(self: Any, request: Request, **kwargs: Any) -> Response:
    data = NewDeploymentSerializer(data=request.data)
    data.is_valid(raise_exception=True)
    if set(request.data) - data.fields.keys():
        raise ValidationError("Only an environment and a commit are taken.")
    ctx = authority_of(request)
    environment = get_object_or_404(
        visible_environments(ctx), pk=data.validated_data["environment"]
    )
    commits = access.load().scoped("source.Commit", ctx)
    commit = get_object_or_404(
        commits.filter(
            repository__project=environment.project_id, repository__use=Repository.Use.MAIN
        ),
        pk=data.validated_data["commit"],
    )
    deployment = _start(request.user, environment, commit)  # type: ignore[arg-type]
    body = DeploymentDetailSerializer(
        Deployment.objects.get(pk=deployment.pk), context=self.get_serializer_context()
    )
    return Response(body.data, status=status.HTTP_201_CREATED)


def _right(ctx: AuthorityContext, deployment: Deployment) -> str | None:
    """The right to deploy to this environment: it also decides who changes the ticks."""
    may = operations.holds_capability(
        ctx.user(), DEPLOY_NONPROD, CHECK, _targets(deployment.environment_id)
    )
    return None if may else reasons.NotAllowed(ACTION.refusal)


def _check_again(request: Request, deployment: Deployment, data: dict[str, Any]) -> dict[str, Any]:
    _check(request.user, deployment)  # type: ignore[arg-type]
    return {"id": deployment.pk}


def _tick(request: Request, deployment: Deployment, data: dict[str, Any]) -> dict[str, Any]:
    deployment = Deployment.objects.select_for_update().get(pk=deployment.pk)
    if deployment.state == Deployment.State.CHECKING:
        raise Conflict(BUSY)
    if deployment.state != Deployment.State.READY:
        raise Conflict(FAILED_CHECK if deployment.plan_version else NO_PLAN)
    plan = deployment.plan
    known = {
        "modules": {row["name"] for row in plan["modules"]},
        "folders": {f["path"] for f in plan["folders"] if f["can_remove"]},
    }
    ticks = dict(deployment.ticks)
    for kind, names in known.items():
        chosen = data.get(kind, {})
        if unknown := sorted(chosen.keys() - names):
            raise DjangoValidationError({kind: [f"The plan has no {', '.join(unknown)[:200]}."]})
        ticks[kind] = {**ticks.get(kind, {}), **chosen}
    if "all_modules" in data:
        ticks["all_modules"] = data["all_modules"]
    # Another plan is shown, and a deploy runs what was shown.
    if planning.present(plan, ticks) != planning.present(plan, deployment.ticks):
        deployment.plan_version += 1
    deployment.ticks = ticks
    deployment.save(update_fields=["ticks", "plan_version"])
    audit.record(
        request.user,  # type: ignore[arg-type]
        "deployment.ticks_changed",
        deployment,
        client=deployment.environment.client,
        detail={"ticks": data},
    )
    return {"id": deployment.pk}


def _rows(queryset: Any, ctx: AuthorityContext, action: str | None) -> Any:
    queryset = queryset.select_related("environment", "requested_by")
    # A list shows no plan, and a plan can be large.
    return queryset.defer("plan", "ticks") if action == "list" else queryset


DEPLOYMENT_API = ModelAPI(
    model="deploy.Deployment",
    declared=False,
    grouped=False,
    list_serializer=DeploymentSerializer,
    detail_serializer=DeploymentDetailSerializer,
    append_only="A deployment is history.",
    prepare=_rows,
    actions=(
        ModelAction(key="check", check=_right, run=_check_again, atomic=False, denial=DENIED),
        ModelAction(key="tick", check=_right, run=_tick, arguments=TickSerializer, denial=DENIED),
    ),
    filter_params={"environment": "environment_id", "project": "environment__project_id"},
    ordering=("-created_at", "-id"),
    ordering_fields=("id", "created_at", "checked_at"),
    search_fields=("commit_title", "commit_number", "environment__name"),
)
DeploymentViewSet = model_viewset(
    DEPLOYMENT_API,
    standalone=True,
    create=extend_schema(
        request=NewDeploymentSerializer, responses={201: DeploymentDetailSerializer}
    )(create_deployment),
)
