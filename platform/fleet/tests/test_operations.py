"""P12: operations, idempotency and plan revisions (real PostgreSQL)."""

import os
import threading

import psycopg
import pytest
from django.core.exceptions import ValidationError
from django.db import connection
from rest_framework.test import APIClient

from base.accounts import services as account_services
from base.accounts.authority import AuthorityContext
from base.accounts.models import Grant, Role
from base.audit.models import AuditEvent
from base.tests.authority_helpers import users as users
from base.tests.authority_helpers import world as world
from base.tests.db_roles_helpers import _manage, migrate_conn  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.tests.operations_helpers import URL, body, client_target, env_target, post, project_target
from fleet.operations import services
from fleet.operations.models import Operation, OperationTarget, PlanRevision

from .operations_helpers import create

pytestmark = pytest.mark.django_db


# --- 1 and 2. idempotency ------------------------------------------------------------------


def test_repeated_identical_request_returns_the_same_operation(world):
    api = api_as(make_admin())
    payload = body(targets=[client_target(world.a)])
    first = post(api, payload)
    assert first.status_code == 202
    data = first.json()
    assert data["state"] == "waiting_for_approval"
    assert data["plan_revision"] == 1
    assert data["status_url"] == f"/api/v1/models/operations.operation/{data['id']}"
    assert first["Location"] == data["status_url"]
    assert set(data) == {
        "id", "state", "action_type", "action_version", "targets", "plan_revision",
        "status_url", "actions",
        "created_at", "updated_at", "requester", "title", "summary", "status", "status_look",
        "environment", "project_name",
    }  # fmt: skip

    second = post(api, payload)
    assert second.status_code == 202
    assert second.json() == data
    assert second["Location"] == data["status_url"]
    assert Operation.objects.count() == 1
    assert PlanRevision.objects.count() == 1
    detail = api.get(data["status_url"]).json()
    assert {key: detail[key] for key in data} == data
    assert detail["approvals"] == [] and detail["steps"] == [] and detail["result"] is None
    assert detail["latest_plan"]["number"] == 1


def test_replay_is_not_sensitive_to_target_order_or_duplicates(world):
    api = api_as(make_admin())
    a, b = client_target(world.a), client_target(world.b)
    first = post(api, body(targets=[b, a, a]))
    assert first.status_code == 202
    assert first.json()["targets"] == [
        {**a, "name": world.a.name, "production": True},
        {**b, "name": world.b.name, "production": True},
    ]  # canonical: sorted, deduplicated, with visible target names
    assert post(api, body(targets=[a, b])).status_code == 202
    assert Operation.objects.count() == 1


def test_same_key_with_a_changed_body_is_409_and_a_new_key_is_a_new_operation(world):
    api = api_as(make_admin())
    first = post(api, body(targets=[client_target(world.a)]))
    changed_arguments = post(api, body("other", targets=[client_target(world.a)]))
    changed_targets = post(api, body(targets=[client_target(world.b)]))
    assert (changed_arguments.status_code, changed_targets.status_code) == (409, 409)
    assert Operation.objects.count() == 1
    fresh = post(api, body("other", targets=[client_target(world.a)]), key="k2")
    assert fresh.status_code == 202
    assert fresh.json()["id"] != first.json()["id"]
    # The key belongs to the principal: another principal's identical key is independent.
    other = make_user("other")
    Grant.objects.create(user=other, role=Role.objects.get(key="developer"), client=world.a)
    mine = post(api_as(other), body(targets=[client_target(world.a)]))
    assert mine.status_code == 202
    assert mine.json()["id"] != first.json()["id"]


# --- 3. concurrency ------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_two_concurrent_identical_requests_produce_one_operation(world):
    # An earlier transactional test flushes the roles that the migrations seeded.
    Role.objects.get_or_create(key="administrator", defaults={"name": "Administrator"})
    admin = make_admin()
    results, errors, barrier = [], [], threading.Barrier(2)
    payload = body(targets=[client_target(world.a)])

    def run() -> None:
        barrier.wait()
        try:
            response = post(api_as(admin), payload, key="same-key")
            results.append((response.status_code, response.json()))
        except Exception as exc:  # collected and asserted below
            errors.append(exc)
        finally:
            connection.close()

    threads = [threading.Thread(target=run) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert sorted(status for status, _ in results) == [202, 202]  # a replay is the first response
    assert results[0][1] == results[1][1]
    assert Operation.objects.count() == 1
    assert PlanRevision.objects.count() == 1
    assert AuditEvent.objects.filter(action="operation.created").count() == 1


# --- 4. plan revisions are immutable -------------------------------------------------------


def test_a_plan_revision_cannot_be_updated_through_the_orm(world):
    op = create(make_admin(), [client_target(world.a)], "k")
    revision = op.plan_revisions.get()
    assert revision.number == 1
    assert revision.content == {
        "targets": [client_target(world.a)],
        "arguments": {"message": "hi"},
        "effects": [{"effect": "echo", "message": "hi"}],
    }
    assert revision.digest == services.sha256_hex(revision.content)
    revision.digest = "tampered"
    with pytest.raises(RuntimeError, match="immutable"):
        revision.save()
    assert op.plan_revisions.get().digest != "tampered"


def test_the_runtime_role_cannot_update_delete_or_truncate_plan_revisions(migrate_conn):  # noqa: F811
    proc = _manage(
        "migrate",
        SHISO_DB_USER="shiso_migrate",
        SHISO_DB_PASSWORD=os.environ["SHISO_MIGRATE_DB_PASSWORD"],
    )
    assert proc.returncode == 0, proc.stderr
    with psycopg.connect(
        host=os.environ["SHISO_DB_HOST"],
        port=os.environ.get("SHISO_DB_PORT", "5432"),
        dbname=os.environ["SHISO_DB_NAME"],
        user="shiso_app",
        password=os.environ["SHISO_DB_PASSWORD"],
        autocommit=True,
    ) as app:
        # Privileges are checked before any row is touched, so no data is needed.
        for sql in (
            "UPDATE operations_planrevision SET digest = 'x' WHERE false",
            "DELETE FROM operations_planrevision WHERE false",
            "TRUNCATE operations_planrevision",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                app.execute(sql)
        assert app.execute("SELECT count(*) FROM operations_planrevision").fetchone() is not None
        privileges = app.execute(
            "SELECT has_table_privilege('shiso_app', 'operations_planrevision', 'INSERT'),"
            " has_table_privilege('shiso_app', 'operations_operation', 'UPDATE')"
        ).fetchone()
        assert privileges == (True, True)  # inserts stay possible; operation state is mutable


# --- states --------------------------------------------------------------------------------


def test_transition_follows_the_map_and_terminal_states_are_final(world):
    op = create(make_admin(), [client_target(world.a)], "k")
    assert services.transition(op, "planning").state == "planning"
    assert Operation.objects.get(pk=op.pk).state == "planning"
    with pytest.raises(ValidationError):
        services.transition(op, "succeeded")  # planning cannot jump to succeeded
    with pytest.raises(ValidationError):
        services.transition(op, "running")
    services.transition(op, "canceled")
    for state in Operation.State.values:
        with pytest.raises(ValidationError):
            services.transition(op, state)
    assert Operation.objects.get(pk=op.pk).state == "canceled"


def test_the_transition_map_covers_every_state_and_only_known_states():
    states = set(Operation.State.values)
    assert set(services.ALLOWED_TRANSITIONS) == states
    assert all(to <= states for to in services.ALLOWED_TRANSITIONS.values())
    assert all(not services.ALLOWED_TRANSITIONS[t] for t in services.TERMINAL)
    assert services.TERMINAL == {"succeeded", "failed", "canceled"}


# --- visibility ----------------------------------------------------------------------------


@pytest.fixture
def ops(world, users) -> dict[str, Operation]:
    admin = users["admin"]
    return {
        "client_a": create(admin, [client_target(world.a)], "1"),
        "project_a1": create(admin, [project_target(world.a1)], "2"),
        "env_a1_stg": create(admin, [env_target(world.envs["A1-stg"])], "3"),
        "client_b": create(admin, [client_target(world.b)], "4"),
        "a_and_b": create(admin, [client_target(world.a), client_target(world.b)], "5"),
        "a1_and_b1": create(admin, [project_target(world.a1), project_target(world.b1)], "6"),
    }


VISIBLE = {
    "admin": {"client_a", "project_a1", "env_a1_stg", "client_b", "a_and_b", "a1_and_b1"},
    "client_a": {"client_a", "project_a1", "env_a1_stg"},
    # the parent client is read context only: its client-level operation stays hidden
    "project_a1": {"project_a1", "env_a1_stg"},
    "env_a1_stg": {"env_a1_stg"},
    "expired": set(),
    "inactive": set(),
    "nobody": set(),
    "nomfa": set(),
}


@pytest.mark.parametrize("who", VISIBLE)
def test_visibility_is_every_target_covered(users, ops, who):
    by_id = {str(op.pk): name for name, op in ops.items()}
    api = api_as(users[who])
    listed = api.get(URL)
    assert listed.status_code == 200
    assert {by_id[row["id"]] for row in listed.json()["results"]} == VISIBLE[who]
    for name, op in ops.items():
        status = api.get(f"{URL}{op.pk}").status_code
        assert status == (200 if name in VISIBLE[who] else 404), (who, name)


def test_context_separates_granted_scope_from_read_context(users, world):
    ctx = AuthorityContext.for_user(users["project_a1"])
    assert ctx.client_ids == {world.a.pk} and ctx.granted_client_ids == frozenset()
    assert ctx.granted_project_ids == {world.a1.pk}
    ctx = AuthorityContext.for_user(users["env_a1_stg"])
    assert ctx.project_ids == {world.a1.pk} and ctx.granted_project_ids == frozenset()
    ctx = AuthorityContext.for_user(users["client_a"])
    assert ctx.granted_client_ids == {world.a.pk}
    assert ctx.granted_project_ids == {world.a1.pk, world.a2.pk}


def test_a_service_account_creates_and_sees_only_inside_its_intersection(users, world, ops):
    owner = users["client_a"]
    admin = users["admin"]
    sa = account_services.create_service_account(admin, owner, "ci")
    account_services.create_grant(admin, sa, Role.objects.get(key="developer"), world.a1)
    _, raw = account_services.issue_api_token(admin, sa)
    api = APIClient()
    api.credentials(HTTP_AUTHORIZATION=f"Bearer {raw}")

    assert {r["id"] for r in api.get(URL).json()["results"]} == {
        str(ops["project_a1"].pk),
        str(ops["env_a1_stg"].pk),
    }
    assert api.get(f"{URL}{ops['client_a'].pk}").status_code == 404
    created = post(api, body(targets=[project_target(world.a1)]), key="sa")
    assert created.status_code == 202
    assert Operation.objects.get(pk=created.json()["id"]).principal == sa
    denied = post(api, body(targets=[client_target(world.a)]), key="sa2")
    assert denied.status_code == 400
    # the owner loses client A: the service account loses everything with it
    Grant.objects.filter(user=owner).delete()
    assert api.get(URL).json()["results"] == []
    assert post(api, body(targets=[project_target(world.a1)]), key="sa3").status_code == 400


# --- creating ------------------------------------------------------------------------------

UNKNOWN = {"targets": ["Unknown target."]}


def test_a_target_outside_the_callers_scope_or_missing_gives_one_identical_400(users, world):
    cases = [
        ("client_a", client_target(world.b)),  # another client
        ("client_a", project_target(world.b1)),
        ("client_a", env_target(world.envs["B1-prod"])),
        ("project_a1", client_target(world.a)),  # read-only parent context
        ("project_a1", project_target(world.a2)),  # sibling
        ("env_a1_stg", project_target(world.a1)),  # read-only parent context
        ("env_a1_stg", env_target(world.envs["A1-prod"])),
        ("client_a", {"type": "client", "id": 999999}),  # nonexistent
        ("client_a", {"type": "environment", "id": 999999}),
        ("admin", {"type": "project", "id": 999999}),
        ("nobody", client_target(world.a)),
    ]
    for who, target in cases:
        response = post(api_as(users[who]), body(targets=[target]), key=f"k-{who}")
        assert response.status_code == 400, (who, target, response.content)
        assert response.json() == UNKNOWN, (who, target)
    # one out-of-scope target spoils an otherwise valid set
    mixed = [client_target(world.a), client_target(world.b)]
    assert post(api_as(users["client_a"]), body(targets=mixed)).json() == UNKNOWN
    assert Operation.objects.count() == 0
    assert OperationTarget.objects.count() == 0


def test_non_administrators_can_create_inside_their_scope(users, world):
    for who, target in (
        ("client_a", client_target(world.a)),
        ("client_a", env_target(world.envs["A2-stg"])),
        ("project_a1", project_target(world.a1)),
        ("project_a1", env_target(world.envs["A1-prod"])),
        ("env_a1_stg", env_target(world.envs["A1-stg"])),
    ):
        response = post(api_as(users[who]), body(targets=[target]), key=f"k-{who}-{target['type']}")
        assert response.status_code == 202, (who, target, response.content)
    # the denormalised owner client is stored on every target row
    row = OperationTarget.objects.get(target_environment=world.envs["A2-stg"])
    assert row.client_id == world.a.pk


@pytest.mark.parametrize(
    "key", [None, "", "   ", "x" * 201], ids=["missing", "empty", "blank", "too_long"]
)
def test_the_idempotency_key_is_required(world, key):
    response = post(api_as(make_admin()), body(targets=[client_target(world.a)]), key=key)
    assert response.status_code == 400
    assert Operation.objects.count() == 0


def test_a_key_of_the_maximum_length_is_accepted(world):
    response = post(api_as(make_admin()), body(targets=[client_target(world.a)]), "x" * 200)
    assert response.status_code == 202


@pytest.mark.parametrize(
    "mutation",
    [
        {"action_type": "nope"},
        {"action_type": None},
        {"action_type": ["noop.echo"]},
        {"action_version": 2},
        {"action_version": "1"},
        {"action_version": True},
        {"action_version": None},
        {"arguments": {}},
        {"arguments": {"message": ""}},
        {"arguments": {"message": "x" * 501}},
        {"arguments": {"message": 5}},
        {"arguments": {"message": "ok", "extra": 1}},
        {"arguments": "hi"},
        {"targets": []},
        {"targets": "client"},
        {"targets": [{"type": "team", "id": 1}]},
        {"targets": [{"type": "client", "id": "1"}]},
        {"targets": [{"type": "client", "id": True}]},
        {"targets": [{"type": "client", "id": 1, "extra": 1}]},
        {"targets": [{"type": "client"}]},
        {"targets": ["client:1"]},
        {"targets": [{"type": "client", "id": 2**63}]},
        {"targets": [{"type": "client", "id": 0}]},
    ],
    ids=lambda m: str(m)[:40],
)
def test_malformed_requests_are_400(world, mutation):
    payload = body(targets=[client_target(world.a)]) | mutation
    response = post(api_as(make_admin()), payload)
    assert response.status_code == 400, response.content
    assert Operation.objects.count() == 0


def test_a_non_object_body_and_anonymous_requests_are_refused(world):
    assert post(api_as(make_admin()), []).status_code == 400  # type: ignore[arg-type]
    assert post(APIClient(), body(targets=[client_target(world.a)])).status_code in (401, 403)


def test_operations_cannot_be_updated_or_deleted_over_the_api(world):
    api = api_as(make_admin())
    op_id = post(api, body(targets=[client_target(world.a)])).json()["id"]
    for method in (api.put, api.patch, api.delete):
        assert method(f"{URL}{op_id}", {}, format="json").status_code == 405
    assert api.put(URL, {}, format="json").status_code == 405
    assert api.get(f"{URL}not-a-uuid").status_code == 404
    assert Operation.objects.get(pk=op_id).state == "waiting_for_approval"


# --- audit ---------------------------------------------------------------------------------


def test_creation_is_audited_once_without_arguments(world):
    canary = "canary-secret-91c2d7"
    admin = make_admin()
    api = api_as(admin)
    payload = body(canary, targets=[client_target(world.a)])
    post(api, payload)
    post(api, payload)  # a replay records nothing
    events = list(AuditEvent.objects.filter(action="operation.created"))
    assert len(events) == 1
    event = events[0]
    op = Operation.objects.get()
    assert (event.actor, event.outcome, event.client_id) == (admin, "success", world.a.pk)
    assert (event.target_type, event.target_id) == ("operations.operation", str(op.pk))
    assert event.detail == {"action_type": "noop.echo", "action_version": 1, "target_count": 1}
    assert canary not in str(list(AuditEvent.objects.values()))
    # the plan (not the audit log) keeps the arguments
    assert canary in str(PlanRevision.objects.get().content)
    # targets of several clients record no single client
    create(admin, [client_target(world.a), client_target(world.b)], "multi")
    assert AuditEvent.objects.filter(action="operation.created", client=None).count() == 1
