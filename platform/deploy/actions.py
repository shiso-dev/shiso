""" "Check deploy" as an operation: it asks the environment's server, and changes nothing on it. Its
steps are asked one after the other (`job_workflows`), so its plan holds the first one only."""

from typing import Any

from django.core.exceptions import ValidationError

from base.accounts.models import User
from base.accounts.permission_keys import DEPLOY_NONPROD, INITIATE_PROD_DEPLOY
from base.configuration.values import settings_value
from base.tenancy.models import Environment
from deploy import checking
from deploy.models import Deployment
from fleet.operations.actions import Action
from fleet.operations.services import hold_place
from server_config import services as server_config
from source.models import Repository

CHECK = "deploy.deployment.check"
MOST_OPEN = 3  # checks of one environment: an agent that is offline holds up its own only
TOO_MANY = (
    f"SHISO is running {MOST_OPEN} checks of this environment already. Wait until one of them has "
    "ended, then try again."
)
NOT_THIS = "This deployment is not one of this environment."
SERVES_OTHERS = (
    "This Odoo service also serves a database of another environment, or one that is in no "
    "environment. SHISO does not deploy to it."
)


def _validate(arguments: Any) -> dict[str, Any]:
    number = arguments.get("deployment") if isinstance(arguments, dict) else None
    if type(number) is not int or not 0 < number < 2**63 or set(arguments) != {"deployment"}:
        raise ValidationError({"arguments": ['Expected {"deployment": id}.']})
    return {"deployment": number}


def _refuse(text: str) -> ValidationError:
    return ValidationError({"targets": [text]})


def _checkable(environment: Environment, viewer: User) -> None:
    """Refuses what no check can help with: known without asking the server."""
    found = server_config.readiness(environment, [], viewer=viewer)
    if not found.ready and not found.check_helps:
        raise _refuse(" ".join(found.reasons))
    runtime = server_config.odoo_of(environment).runtime
    if runtime.certain_environments() != {environment.pk}:
        raise _refuse(SERVES_OTHERS)


def _plan(
    targets: list[dict[str, Any]], arguments: dict[str, Any], viewer: User
) -> list[dict[str, Any]]:
    if len(targets) != 1:
        raise _refuse(server_config.ONE_ENVIRONMENT)
    environment = Environment.objects.get(pk=targets[0]["id"])
    deployment = Deployment.objects.filter(
        pk=arguments["deployment"],
        environment=environment,
        commit__repository__project=environment.project_id,
        commit__repository__use=Repository.Use.MAIN,
    ).first()
    if deployment is None:
        raise _refuse(NOT_THIS)
    _checkable(environment, viewer)
    wanted = {"release": deployment.commit_number, "addons_path": None}
    step = server_config.check_step(environment, wanted)
    hold_place(
        (CHECK,),
        {"target_rows__target_environment": environment.pk},
        MOST_OPEN,
        TOO_MANY,
        [environment.client_id],
        int(settings_value("source.fetches_per_client")),
    )
    return [{"effect": "agent_task", **step}]


ACTION = Action(
    title="Check deploy",
    version=1,
    validate=_validate,
    plan=_plan,
    requires_approval=False,  # it changes nothing
    target_types=frozenset({"environment"}),
    workflow="DeployCheckWorkflow",
    capability=DEPLOY_NONPROD,
    production_capability=INITIATE_PROD_DEPLOY,
    request_is_enough=True,
    holds_place=True,
    steps=checking.steps_of,
    complete=checking.complete,
    uncancellable="A deploy check cannot be cancelled.",
    keep_result=server_config.keep_check_result,
    refusal="You do not have permission to deploy to this environment.",
    rows=lambda effects, viewer: [
        {"what": "Check what a deploy would do", "file": "", "before": "", "after": ""}
    ],
)
