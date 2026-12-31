"""The newest operation an environment's page shows (a part of the environment detail)."""

from typing import Any

from django.db.models import Q

from base.accounts.authority import AuthorityContext
from base.tenancy.models import Environment
from fleet.operations.api import OperationSerializer, with_plan_revision
from fleet.operations.record_filters import naming
from fleet.operations.services import visible_operations


def latest_operation_for(
    env: Environment, ctx: AuthorityContext, context: dict[str, Any]
) -> dict[str, Any] | None:
    latest = (
        with_plan_revision(visible_operations(ctx))
        .filter(
            Q(target_rows__target_environment=env)
            | naming(env.pk)
            | Q(target_rows__target_project_id=env.project_id)
            | Q(target_rows__target_client_id=env.client_id)
        )
        .order_by("-created_at", "-id")
        .first()
    )
    return OperationSerializer(latest, context=context).data if latest else None
