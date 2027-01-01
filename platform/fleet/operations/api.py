"""Operations on the generic model API (decisions 0153, 0154).

`OPERATION_API` declares the scope, the serializers and every action; the engine serves them at
`/api/v1/models/operations.operation/`. Creating stays
custom: it is idempotent by a required key and the target scope check lives in
`services.create_operation`. There is no update or delete: an operation is history, so the model
is append-only and its delete reason stays in the action menu of the record (`read_api`).

Each action runs the existing service, which re-checks under a row lock and writes its own denial
row, so the actions are `atomic=False` (the engine must not roll that row back).
"""

from collections.abc import Callable
from typing import Any

from django.core.exceptions import ValidationError
from django.db.models import Max, OuterRef, Prefetch, Q, QuerySet, Subquery
from django.db.models.lookups import IContains
from drf_spectacular.utils import OpenApiParameter, extend_schema, inline_serializer
from rest_framework import serializers, status
from rest_framework.request import Request
from rest_framework.response import Response

from base import shell_parts
from base.accounts import action_reasons as reasons
from base.accounts.authority import (
    AuthorityContext,
    visible_clients,
    visible_environments,
    visible_projects,
)
from base.accounts.idempotency import idempotent
from base.accounts.models import User
from base.accounts.read_api import shown_name
from base.accounts.scoping import Conflict, authority_of
from base.view_engine.filters import keys_named
from base.view_engine.model_api import ModelAction, ModelAPI, model_viewset
from fleet import permission_keys
from fleet.agents import operation_recovery as recovery
from fleet.agents.models import Host
from fleet.operations import approvals, decisions, record_filters, services
from fleet.operations.actions import ACTIONS
from fleet.operations.models import Operation, OperationTarget, PlanRevision
from fleet.operations.models.operation import REASON_LENGTH
from fleet.operations.read_api import OperationDetailSerializer as OperationDetailSerializer
from fleet.operations.read_api import OperationSerializer as OperationSerializer


def _targets_named(request: Request, word: str) -> Q:
    """Operations on a record with `word` in its name; only names this person is shown."""
    ctx = authority_of(request)
    hosts = (
        Host.objects.all()
        if ctx.holds(permission_keys.DISCOVER_HOSTS, "all")
        else Host.objects.none()
    )
    named = Q()
    for field, rows in (
        ("target_client", visible_clients(ctx)),
        ("target_project", visible_projects(ctx)),
        ("target_environment", visible_environments(ctx)),
        ("target_host", hosts),
    ):
        named |= Q(**{f"{field}__in": rows.filter(name__icontains=word).values("pk")})
    return Q(pk__in=OperationTarget.objects.filter(named).values("operation_id"))


def _summary_holds(request: Request, word: str) -> Q:
    """The column reads "<title of the action> on <names>".
    shortcut: what an action adds to its title is not found; store the heading if missed."""
    titles = {key: action.title for key, action in ACTIONS.items()}
    named = Q(action_type__in=keys_named(word, titles)) | _targets_named(request, word)
    if word.casefold() == "on":  # the heading's own joining word, so a whole heading is found
        named |= Q(pk__in=OperationTarget.objects.values("operation_id"))
    return named


def _requester_holds(request: Request, word: str) -> Q:
    return Q(IContains(shown_name("principal__"), word))


def with_plan_revision(qs: QuerySet[Operation]) -> QuerySet[Operation]:
    # the plan's effects say who may approve each row (`services.latest_effects`)
    # a filter, not DISTINCT ON: the rows' `plan_revisions` manager keeps building on this queryset
    of_operation = PlanRevision.objects.filter(operation=OuterRef("operation")).order_by("-number")
    newest = PlanRevision.objects.filter(number=Subquery(of_operation.values("number")[:1]))
    return (
        qs.select_related("principal")
        .annotate(latest_plan_revision=Max("plan_revisions__number"))
        .prefetch_related(Prefetch("plan_revisions", queryset=newest))
    )


def prepare_operations(
    qs: QuerySet[Operation], ctx: AuthorityContext, action: str | None
) -> QuerySet[Operation]:
    qs = with_plan_revision(qs).order_by("-created_at", "-id")
    if action == "list":
        return qs.defer("result")
    return qs.prefetch_related("approvals__approver", "approvals__plan_revision")


def actor(ctx: AuthorityContext) -> User:
    # shortcut: one extra query to hand the services their user; pass the user through the check
    # signature if more models need it.
    return User.objects.get(pk=str(ctx.user_id))


def body(*names: str) -> type[serializers.Serializer[Any]]:
    """Fields passed to the service as sent: the service owns the wording of its 400s."""
    fields = {n: serializers.JSONField(required=False, allow_null=True) for n in names}
    return type("ActionBody", (serializers.Serializer,), fields)


def detail_body(request: Request, operation: Operation) -> dict[str, Any]:
    ctx = AuthorityContext.for_user(request.user)
    fresh = prepare_operations(services.visible_operations(ctx), ctx, "retrieve").get(
        pk=str(operation.pk)
    )
    return dict(OperationDetailSerializer(fresh, context={"request": request}).data)


def decided(
    run: Callable[[User, Operation, dict[str, Any]], Any],
) -> Callable[[Request, Any, dict[str, Any]], dict[str, Any]]:
    """One service call, a refused state as 409, then the new detail."""

    def go(request: Request, operation: Any, data: dict[str, Any]) -> dict[str, Any]:
        try:
            run(request.user, operation, data)  # type: ignore[arg-type]
        except approvals.OperationConflict as exc:
            raise Conflict(str(exc)) from None
        return detail_body(request, operation)

    return go


_deal_with = decided(lambda user, op, data: decisions.deal_with(user, op, data.get("note")))


def run_deal_with(request: Request, operation: Any, data: dict[str, Any]) -> dict[str, Any]:
    """The new detail, and `covered`: another row of Attention stands for this operation, so that
    it is that row which goes, later."""
    # asked before: an ended operation is counted by nothing
    covered = ("failed_operation", str(operation.pk)) in shell_parts.covered_rows(request)
    return {**_deal_with(request, operation, data), "covered": covered}


def run_approve(request: Request, operation: Any, data: dict[str, Any]) -> dict[str, Any]:
    try:
        approvals.approve_operation(
            request.user,  # type: ignore[arg-type]
            operation,
            data.get("plan_revision"),
            data.get("code"),
        )
    except approvals.WrongCode as exc:
        raise ValidationError({"code": [str(exc)]}) from None  # the denial row is its context
    except approvals.OperationConflict as exc:
        raise Conflict(str(exc)) from None
    return detail_body(request, operation)


OPERATION_API = ModelAPI(
    model="operations.Operation",
    no_new="An operation is recorded when an action is started, for example on a server.",
    prepare=prepare_operations,
    list_serializer=OperationSerializer,
    detail_serializer=OperationDetailSerializer,
    edit=lambda ctx, obj: reasons.OPERATION_HISTORY,
    append_only=reasons.OPERATION_HISTORY,
    pk_type="uuid",
    actions=(
        ModelAction(
            key="approve",
            # not `check_approve`: the service refuses an own request with 403, audited
            check=lambda ctx, op: approvals.check_decide(
                approvals.approval_context(actor(ctx)), op
            ),
            run=run_approve,
            arguments=body("plan_revision", "code"),
            atomic=False,
            denial="approval.denied",
        ),
        ModelAction(
            key="reject",
            check=lambda ctx, op: approvals.check_reject(
                approvals.approval_context(actor(ctx)), op
            ),
            run=decided(lambda user, op, data: decisions.reject(user, op, data.get("reason"))),
            arguments=body("reason"),
            atomic=False,
            denial="operation.reject_denied",
        ),
        ModelAction(
            key="revise",
            check=lambda ctx, op: approvals.check_revise(actor(ctx), op, True),
            run=decided(
                lambda user, op, data: approvals.revise_plan(user, op, data.get("arguments"))
            ),
            arguments=body("arguments"),
            atomic=False,
            denial="operation.revise_denied",
        ),
        ModelAction(
            key="cancel",
            check=lambda ctx, op: decisions.check_cancel(ctx, actor(ctx), op, True),
            run=decided(lambda user, op, data: decisions.cancel(user, op, data.get("reason"))),
            arguments=body("reason"),
            atomic=False,
            denial="operation.cancel_denied",
        ),
        ModelAction(
            key="fail",
            check=recovery.check_fail,
            run=decided(lambda user, op, data: recovery.fail_by_hand(user, op, data.get("note"))),
            arguments=body("note"),
            atomic=False,
            denial="operation.fail_denied",
        ),
        ModelAction(
            key="retry",
            check=recovery.check_retry,
            run=decided(lambda user, op, data: recovery.retry_operation(user, op)),
            atomic=False,
            denial="operation.retry_denied",
        ),
        ModelAction(
            key="deal_with",
            check=lambda ctx, op: decisions.check_deal_with(actor(ctx), op, True),
            run=run_deal_with,
            arguments=body("note"),
            atomic=False,
            denial="operation.deal_with_denied",
        ),
    ),
    filter_params={
        "action_version": "action_version",
        "environment": "target_rows__target_environment_id",  # matched by `filter_records`
        "project": "target_rows__target_project_id",
        "client": "target_rows__target_client_id",
        "host": "target_rows__target_host_id",
    },
    filter_records={
        "environment": record_filters.in_environment,
        "within_project": record_filters.within_project,
        "resource": record_filters.on_resource,
    },
    filter_text={
        "state": "state",
        "status": "status",
        "action_type": "action_type",
        "created_at": "created_at",
        "updated_at": "updated_at",
    },
    ordering=("-created_at", "-id"),
    ordering_fields=("id", "state", "status", "action_type", "action_version", "created_at"),
    search_fields=("summary", "targets", "requester"),
    search_words={
        "summary": _summary_holds,
        "targets": _targets_named,
        "requester": _requester_holds,
    },
)


@extend_schema(
    parameters=[
        OpenApiParameter(
            "Idempotency-Key",
            str,
            OpenApiParameter.HEADER,
            required=True,
            description="1 to 200 characters; replay returns the existing operation.",
        )
    ],
    request=inline_serializer(
        "OperationCreate",
        fields={
            "action_type": serializers.CharField(),
            "action_version": serializers.IntegerField(),
            "targets": inline_serializer(
                "OperationTarget",
                fields={
                    "type": serializers.ChoiceField(choices=services.TARGET_TYPES),
                    "id": serializers.IntegerField(min_value=1, max_value=2**63 - 1),
                },
                many=True,
                min_length=1,
            ),
            "arguments": serializers.DictField(),
            "reason": serializers.CharField(
                required=False, allow_blank=True, max_length=REASON_LENGTH
            ),
            "as_request": serializers.BooleanField(required=False),
        },
    ),
    responses={200: OperationSerializer, 202: OperationSerializer},
)
@idempotent(required=True, canonical=services.canonical_request)
def create_operation(self: Any, request: Request, **kwargs: Any) -> Response:
    data: Any = request.data
    if not isinstance(data, dict):
        raise ValidationError("Expected a JSON object.")
    try:
        operation, created = services.create_operation(
            request.user,  # type: ignore[arg-type]
            action_type=data.get("action_type"),
            action_version=data.get("action_version"),
            targets=data.get("targets"),
            arguments=data.get("arguments"),
            idempotency_key=request.headers.get("Idempotency-Key", ""),
            reason=data.get("reason"),
            as_request=data.get("as_request"),
        )
    except (services.AnswerChanged, services.AlreadyWaiting) as exc:
        raise Conflict(str(exc)) from None
    except services.IdempotencyConflict:
        raise Conflict("This Idempotency-Key was used with a different request.") from None
    payload = OperationSerializer(
        with_plan_revision(Operation.objects.filter(pk=operation.pk)).get(),
        context=self.get_serializer_context(),
    ).data
    return Response(
        payload,
        status=status.HTTP_202_ACCEPTED if created else status.HTTP_200_OK,
        headers={"Location": payload["status_url"]},
    )


OperationViewSet = model_viewset(OPERATION_API, create=create_operation)
