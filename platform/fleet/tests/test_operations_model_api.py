"""Operations on the generic model API: the old answers and every protection kept (MOD0)."""

from typing import Any

import pytest
from allauth.mfa.models import Authenticator
from rest_framework import serializers

from base.audit.models import AuditEvent
from base.tests.approvals_helpers import grant
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.tests.mfa_helpers import clock, code_at
from base.tests.operations_helpers import client_target, env_target
from base.view_engine.model_api import reject_undeclared
from fleet.operations import approvals, services
from fleet.operations.api import OPERATION_API
from fleet.operations.models import Approval, Operation

from .operations_helpers import create

pytestmark = pytest.mark.django_db

GENERIC = "/api/v1/models/operations.operation"
VERBS = ("approve", "reject", "revise", "cancel", "fail", "retry")


def act(base: str, user: Any, op: Operation, verb: str, key: str | None = None, **body: Any) -> Any:
    headers: dict[str, Any] = {} if key is None else {"HTTP_IDEMPOTENCY_KEY": key}
    url = f"{base}/{op.pk}/actions/{verb}" if base == GENERIC else f"{base}/{op.pk}/{verb}"
    return api_as(user).post(url, body, format="json", **headers)


def denied(action: str) -> int:
    return AuditEvent.objects.filter(action=action, outcome="denied").count()


def test_every_operation_action_is_declared_once():
    assert [a.key for a in OPERATION_API.actions] == [*VERBS, "deal_with", "clear_history"]


def test_an_operation_has_no_write_route_but_create(world):
    admin = make_admin()
    op = create(admin, [client_target(world.a)], "k")
    api = api_as(admin)
    for method in (api.put, api.patch, api.delete):
        assert method(f"{GENERIC}/{op.pk}", {}, format="json").status_code == 405
    assert Operation.objects.filter(pk=op.pk).exists()


def test_create_through_the_generic_route_needs_a_key_and_replays(world):
    api = api_as(make_admin())
    payload = {
        "action_type": "noop.echo",
        "action_version": 1,
        "targets": [client_target(world.a)],
        "arguments": {"message": "hi"},
    }
    assert api.post(f"{GENERIC}/", payload, format="json").status_code == 400
    first = api.post(f"{GENERIC}/", payload, format="json", HTTP_IDEMPOTENCY_KEY="g1")
    again = api.post(f"{GENERIC}/", payload, format="json", HTTP_IDEMPOTENCY_KEY="g1")
    assert (first.status_code, again.status_code) == (202, 202)
    assert first.json()["id"] == again.json()["id"] and Operation.objects.count() == 1


# --- production approvals keep every protection through the generic route --------------------


@pytest.fixture
def prod(world):
    from allauth.mfa.utils import decrypt

    admin = make_admin()
    secret = decrypt(Authenticator.objects.get(user=admin, type="totp").data["secret"])
    return admin, secret, create(admin, [env_target(world.envs["A1-prod"])], "k")


def test_production_approval_without_a_code_is_a_400_and_writes_nothing(prod):
    admin, _, op = prod
    response = act(GENERIC, admin, op, "approve", plan_revision=1)
    assert response.status_code == 400 and "code" in response.json()
    assert Approval.objects.count() == 0


@pytest.mark.parametrize("key", [None, "wrong-1"])
def test_a_wrong_code_is_a_400_audited_once_with_or_without_a_key(prod, key):
    admin, _, op = prod
    with clock():
        response = act(GENERIC, admin, op, "approve", key, plan_revision=1, code="000000")
    assert response.status_code == 400 and response.json()["code"]
    assert Approval.objects.count() == 0
    assert denied("approval.denied") == 1


def test_a_retry_with_the_same_key_after_a_400_runs_afresh(prod):
    admin, secret, op = prod
    with clock():
        assert act(GENERIC, admin, op, "approve", "same", plan_revision=1).status_code == 400
        right = act(GENERIC, admin, op, "approve", "same", plan_revision=1, code=code_at(secret))
    assert right.status_code == 200, right.content
    assert right.json()["state"] == "queued" and Approval.objects.count() == 1


@pytest.mark.parametrize("key", [None, "deny-1"])
def test_a_role_that_may_not_approve_is_a_403_with_one_denial_row(world, key):
    dev = make_user("dev")
    grant(dev, "developer", client=world.a)
    op = create(dev, [client_target(world.a)], "k")
    assert act(GENERIC, dev, op, "approve", key, plan_revision=1).status_code == 403
    assert denied("approval.denied") == 1


def test_the_generic_check_refuses_before_the_service_runs(world):
    # the check refuses before the service is called: only the engine writes this row
    dev, other = make_user("dev"), make_admin()
    grant(dev, "developer", client=world.a)
    op = create(dev, [client_target(world.a)], "k")
    assert act(GENERIC, other, op, "revise", arguments={"message": "x"}).status_code == 403
    assert denied("operation.revise_denied") == 1


# --- A01: scope, declared and undeclared names ----------------------------------------------


@pytest.mark.parametrize("verb", [*VERBS, "undeclared"])
def test_another_clients_operation_is_404_for_every_action_and_name(world, verb):
    stranger = make_user("stranger")
    grant(stranger, "developer", client=world.b)
    op = create(make_admin(), [client_target(world.a)], "k")
    response = act(GENERIC, stranger, op, verb, plan_revision=1)
    assert response.status_code == 404
    assert Operation.objects.get(pk=op.pk).state == "waiting_for_approval"
    assert denied("approval.denied") == 0


def test_an_undeclared_name_and_a_list_level_action_are_404_even_for_an_administrator(world):
    admin = make_admin()
    op = create(admin, [client_target(world.a)], "k")
    assert act(GENERIC, admin, op, "succeed", note="x").status_code == 404
    assert api_as(admin).post(f"{GENERIC}/actions/approve", {}, format="json").status_code == 404


# --- fields hidden from a role ---------------------------------------------------------------


class Narrowed(serializers.Serializer):  # type: ignore[type-arg]
    open_field = serializers.CharField()
    secret_field = serializers.CharField()

    def visible_fields(self) -> set[str]:
        return {"open_field"}  # what the role may see is also all it may write


def test_a_writable_field_hidden_from_the_role_is_refused():
    reject_undeclared(Narrowed(), {"open_field": "x"})
    with pytest.raises(serializers.ValidationError) as caught:
        reject_undeclared(Narrowed(), {"secret_field": "x"})
    assert "secret_field" in caught.value.detail


def test_a_service_checks_still_hold_without_the_engine(world):
    # the service re-checks under its row lock, so a race past the engine's check is still refused
    dev = make_user("dev")
    grant(dev, "developer", client=world.a)
    op = create(dev, [client_target(world.a)], "k")
    with pytest.raises(Exception, match="approving"):
        approvals.approve_operation(dev, op, 1)
    assert services.latest_revision(op).number == 1
