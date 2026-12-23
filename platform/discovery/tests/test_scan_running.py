"""SCANBTN: a second manual scan is refused while a scan of the server is open (not over)."""

from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIRequestFactory

from base.accounts import action_reasons as reasons
from base.accounts.models import User
from base.accounts.scoping import Conflict
from base.tests.invitations_grants_helpers import api_as, make_admin
from discovery.tests.test_scan_button import person
from fleet.agents.api import run_scan
from fleet.operations import services
from fleet.operations.models import Operation
from fleet.operations.services import TERMINAL
from fleet.tests.agents_helpers import make_host

pytestmark = pytest.mark.django_db


def admin_user() -> Any:
    """One administrator per test (the database is rolled back between tests)."""
    return User.objects.filter(username="scanrun-admin").first() or make_admin("scanrun-admin")


RUNNING = "A scan is already running on this server."


def start(host: Any, key: str = "k") -> Operation:
    operation, _ = services.create_operation(
        admin_user(), action_type="host.discover", action_version=1, arguments={},
        targets=[{"type": "host", "id": host.pk}], idempotency_key=f"{key}:{host.pk}",
    )  # fmt: skip
    return operation


def scan_state(user: Any, host: Any) -> dict[str, Any]:
    body = api_as(user).get(f"/api/v1/models/agents.host/{host.pk}").json()
    scan: dict[str, Any] = body["actions"]["scan"]
    return scan


def post(user: Any, host: Any) -> Any:
    return api_as(user).post(
        f"/api/v1/models/agents.host/{host.pk}/actions/scan", {}, format="json"
    )


def test_the_reason_is_with_the_other_reasons():
    assert reasons.SCAN_RUNNING == RUNNING


def test_an_open_scan_disables_scan_with_the_reason_and_the_server_refuses_with_409():
    host = make_host("scanrun-open", enrolled=True)
    admin = admin_user()
    assert scan_state(admin, host)["allowed"] is True
    assert post(admin, host).status_code == 200
    assert scan_state(admin, host) == {"allowed": False, "reason": RUNNING}
    before = Operation.objects.filter(action_type="host.discover").count()
    assert post(admin, host).status_code == 409
    assert Operation.objects.filter(action_type="host.discover").count() == before


def test_another_server_is_not_held():
    held, free = make_host("scanrun-held", enrolled=True), make_host("scanrun-free", enrolled=True)
    start(held)
    assert scan_state(admin_user(), free)["allowed"] is True


def test_the_role_reason_comes_first():
    host = make_host("scanrun-role", enrolled=True)
    start(host)
    assert scan_state(person("scanrun-adder", "add_servers"), host)["reason"] == reasons.SCAN_ROLE


@pytest.mark.parametrize("state", [*sorted(TERMINAL), "needs_attention"])  # a lost scan too
def test_a_scan_that_is_over_no_longer_holds_the_button(state):
    host = make_host(f"scanrun-{state}", enrolled=True)
    operation = start(host)
    Operation.objects.filter(pk=operation.pk).update(state=state)
    assert scan_state(admin_user(), host)["allowed"] is True
    assert post(admin_user(), host).status_code == 200


def test_the_fifteen_minute_rescan_is_not_held_by_a_manual_scan():
    host = make_host("scanrun-rescan", enrolled=True)
    start(host)
    start(host, key="rescan")  # create_operation as discovery/rescan.py calls it
    assert Operation.objects.filter(action_type="host.discover").count() == 2


def test_a_request_that_checked_before_the_other_one_started_is_refused_under_the_lock():
    host = make_host("scanrun-race", enrolled=True)
    stale = type(host).objects.get(pk=host.pk)  # what the second request read before the first
    start(host)
    request = APIRequestFactory().post("/")
    request.user = admin_user()
    before = Operation.objects.count()
    with pytest.raises(Conflict):
        run_scan(request, stale, {})
    assert Operation.objects.count() == before


def test_the_servers_list_asks_the_same_number_of_queries_for_one_server_or_many():
    admin = admin_user()
    make_host("scanrun-first", enrolled=True)
    client = api_as(admin)

    def queries() -> int:
        with CaptureQueriesContext(connection) as ctx:
            assert client.get("/api/v1/models/agents.host/").status_code == 200
        return len(ctx)

    client.get("/api/v1/models/agents.host/")  # warm caches
    one = queries()
    for index in range(6):
        start(make_host(f"scanrun-many-{index}", enrolled=True))
    assert queries() == one
