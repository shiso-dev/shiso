"""What server configuration adds to the agent (decision 0163): the yes for the server, which the
agent reports, held against SHISO's own key. It is for people to read only."""

import uuid
from collections import Counter
from collections.abc import Sequence
from datetime import timedelta
from typing import Any

from cryptography.fernet import InvalidToken
from django.utils import timezone
from rest_framework.request import Request

from base import retention
from base.accounts.authority import AuthorityContext
from base.accounts.scoping import Conflict, authority_of
from base.audit import services as audit
from base.inheritance import Extends, computed
from base.tracking import log
from base.vault.models import Secret
from base.view_engine.model_api import ModelAction
from fleet.agents.models import Host
from fleet.operations import record_filters
from fleet.operations import services as operations
from fleet.operations.models import Operation, PlanRevision
from mail.models import Message
from server_config import services, setup, state
from server_config.models import EnvironmentSetup, SignedOrder

ALLOW_REFUSED = "You do not have permission to allow operations on a server."
NO_KEY = (
    "SHISO cannot read its signing key, so no server can be given it. "
    "Whoever runs SHISO itself can repair this."
)
ALLOW_COMMAND = "sudo shiso-agent job allow server --approval-key {}"
BY_AGENT = "Reported by the agent."
SAID = {
    "server_allowed": "Operations allowed on this server.",
    "server_not_allowed": "Operations no longer allowed on this server.",
    "server_key_changed": "The server's approval key changed.",
}
TOLD_AT_MOST_EVERY = timedelta(hours=1)


def _check_allow(ctx: AuthorityContext, host: Any) -> str | None:
    return None if setup.manages_servers(ctx) else ALLOW_REFUSED


def _run_allow(request: Request, host: Any, data: dict[str, Any]) -> dict[str, Any]:
    """The line that is typed on the server, with SHISO's key. The key is no secret."""
    key = AgentServerYes.approval_key()
    if not key:
        raise Conflict(NO_KEY)
    return {"command": ALLOW_COMMAND.format(key)}


class HostYes(Extends):
    _inherit = "agents.Host"

    record_actions = (
        ModelAction(key="allow_operations", check=_check_allow, run=_run_allow, operation="read"),
    )


class AgentServerYes(Extends):
    _inherit = "agents.Agent"

    @classmethod
    def approval_key(cls) -> str | None:
        try:
            return services.public_key()
        except (Secret.DoesNotExist, InvalidToken):
            return ""  # SHISO can sign nothing: no key of a server is current

    def on_server_keys(self, before: list[str] | None) -> None:
        """One audit line for each change the agent reports, and at most one message an hour."""
        super().on_server_keys(before)  # type: ignore[misc]
        keys = self.server_keys  # type: ignore[attr-defined]
        event = None
        if keys and not before:
            event = "server_allowed"
        elif before and not keys:
            event = "server_not_allowed"
        elif before and keys and before != keys:
            event = "server_key_changed"
        if event:
            audit.record(
                None,
                f"server_config.{event}",
                self.host,  # type: ignore[attr-defined]
                detail={"agent_id": str(self.pk), "public_keys": ", ".join(keys)},
            )
        _tell(self, event)


def _tell(agent: Any, event: str | None) -> None:
    """A held agent cannot fill the chatter; the audit has every change. What was held back is
    told with the first heartbeat after the hour, as the yes stands then."""
    told = (
        Message.objects.filter(
            model=Host._meta.label_lower,
            record_id=str(agent.host_id),
            body__endswith=BY_AGENT,
        )
        .order_by("-created_at", "-pk")
        .values_list("body", "created_at")
        .first()
    )
    if told and told[1] > timezone.now() - TOLD_AT_MOST_EVERY:
        return
    if not event:  # nothing changed now: only what the newest message has wrong
        allowed = bool(agent.server_keys)
        if not told or told[0].startswith(SAID["server_not_allowed"]) != allowed:
            return
        event = "server_allowed" if allowed else "server_not_allowed"
    log(agent.host, None, f"{SAID[event]} {BY_AGENT}")


def _offered(ready: bool) -> ModelAction:
    """The one dialog, from the header until a part is set up and from the gear afterwards. It
    opens with what this action answers: nothing is written."""

    def check(ctx: AuthorityContext, environment: Any) -> str | None:
        return state.check(ctx, environment, ready=ready)

    def run(request: Request, environment: Any, data: dict[str, Any]) -> dict[str, Any]:
        waiting = _waiting([environment], request).get(environment.pk)
        return {**state.choices(environment), "waiting": waiting}

    key = "change_server_setup" if ready else "set_up_server"
    return ModelAction(key=key, check=check, run=run, operation="read", shows_reason=True)


class EnvironmentServerSetup(Extends):
    _inherit = "tenancy.Environment"

    record_actions = (_offered(ready=False), _offered(ready=True))

    @computed(schema={"type": "string"}, detail_only=True)
    def server_setup(cls, records: Sequence[Any], request: Request) -> dict[Any, Any]:
        """Whether the jobs for the environment are installed on its server."""
        rows = list(EnvironmentSetup.objects.filter(environment__in=records))
        waiting = _waiting(records, request)
        ctx = authority_of(request)
        return {
            env.pk: state.words(
                env,
                [r for r in rows if r.environment_id == env.pk],
                ctx,
                waiting=env.pk in waiting,
            )
            for env in records
        }

    @computed(schema={"type": "string", "nullable": True}, detail_only=True)
    def server_setup_operation(cls, records: Sequence[Any], request: Request) -> dict[Any, Any]:
        """The set-up that waits for approval, or what the server refused, for who may see it."""
        found = {**_refused(records, request), **_waiting(records, request)}
        return {env.pk: found.get(env.pk) for env in records}


def _waiting(environments: Sequence[Any], request: Request) -> dict[int, str]:
    found = operations.visible_operations(authority_of(request)).filter(
        action_type=setup.APPLY, state=Operation.State.WAITING_FOR_APPROVAL
    )
    named = PlanRevision.objects.filter(
        operation__in=found, **{f"{record_filters.NAMED}__in": [e.pk for e in environments]}
    )
    rows = named.values_list(record_filters.NAMED, "operation_id")
    return {environment: str(operation) for environment, operation in rows}


def _refused(environments: Sequence[Any], request: Request) -> dict[int, str]:
    """Where the field says "Refused": the newest check or set-up of what the server refused."""
    rows = list(EnvironmentSetup.objects.filter(environment__in=environments))
    ready = {row.environment_id for row in rows if row.set_up}
    refused = {
        (row.environment_id, row.part, row.database_number)
        for row in rows
        if row.refused and row.environment_id not in ready
    }
    if not refused:
        return {}
    finished = operations.visible_operations(authority_of(request)).filter(
        action_type__in=(setup.LOOK, setup.APPLY),
        state__in=(Operation.State.SUCCEEDED, Operation.State.FAILED),
    )
    named = {f"{record_filters.NAMED}__in": [environment for environment, _, _ in refused]}
    plans = PlanRevision.objects.filter(operation__in=finished, **named)
    found = {}
    for environment, step, operation in plans.order_by("operation__created_at").values_list(
        record_filters.NAMED, "content__effects__0", "operation_id"
    ):
        order = step.get("order") or step["args"]["setup"]
        if (environment, *state.kept_under(order)) in refused:
            found[environment] = str(operation)
    return found


def _not_done(operation: Operation) -> bool:
    """A set-up that failed, or a check that the server refused: the check itself succeeded."""
    if operation.action_type == setup.APPLY:
        return operation.state == Operation.State.FAILED
    if operation.action_type != setup.LOOK or operation.state != Operation.State.SUCCEEDED:
        return False
    return bool(setup.shown(operation)["result"] == "refused")


class SetupAnswer(Extends):
    _inherit = "operations.Operation"

    status_look = {"status": {setup.REFUSED: ("warning", "warning")}}

    @computed(schema={"type": "string", "nullable": True}, detail_only=True)
    def server_answer(cls, records: Sequence[Any], request: Request) -> dict[Any, Any]:
        """The server's name where it refused a check or a set-up failed, and this person may read
        why: the page then asks for the server's words, which leave by their own address only."""
        found: dict[Any, Any] = {record.pk: None for record in records}
        if not setup.manages_servers(authority_of(request)):
            return found
        if failed := [r for r in records if _not_done(r)]:
            names = dict(
                Host.objects.filter(pk__in=[r.targets[0]["id"] for r in failed]).values_list(
                    "pk", "name"
                )
            )
            found.update({r.pk: names.get(r.targets[0]["id"]) for r in failed})
        return found

    @classmethod
    def delete_children(cls, ids: Sequence[uuid.UUID]) -> Counter[str]:
        """Also the signed orders of their tasks, which go before the tasks do."""
        orders = SignedOrder.objects.filter(task__operation_id__in=ids)
        count = retention.delete_protected(orders)
        counts: Counter[str] = super().delete_children(ids)  # type: ignore[misc]
        counts["signed_orders"] = count
        return counts
