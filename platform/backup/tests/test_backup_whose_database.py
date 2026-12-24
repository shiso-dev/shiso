"""A backup keeps and shows only what belonged to its own environment. A database can move to
another client's environment, and another service can take it over, at any moment."""

from typing import Any

import pytest
from django.utils import timezone
from temporalio.exceptions import ApplicationError

from backup.models import Backup
from base.tests.authority_helpers import api_as, grant, make_user
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import make_admin
from discovery.adoption import change_resource
from discovery.models import Relation, Resource, Scan
from discovery.models.resource import UNCONFIRMED
from fleet.operations.models import Operation
from fleet.tests.agents_helpers import make_operation
from workflows import activities
from workflows.tests.service_control_helpers import one_connection as one_connection

from .backup_helpers import (
    begin,
    database,
    end,
    finished,
    not_allowed,
    odoo,
    second_database,
    start,
    take,
)

pytestmark = pytest.mark.django_db
BACKUPS = "/api/v1/models/backup.backup/"
OPERATIONS = "/api/v1/models/operations.operation/"
OF_B = ("client-b", "18.0-of-b", "secret_b")  # no time of day contains one of these


@pytest.fixture
def env(world: Any, monkeypatch: Any) -> Any:
    monkeypatch.setattr(activities, "ANSWER_SECONDS", 0)
    odoo([world.envs["A1-prod"]])
    return world.envs["A1-prod"]


@pytest.fixture
def ann(world: Any) -> Any:
    user = make_user("ann")
    grant(user, "functional_consultant", client=world.a)
    return api_as(user)


def service_of_b(db: Resource) -> None:
    """The next scan finds the other client's service on the database, and the old one no more."""
    old = Resource.objects.get(kind="runtime")
    now = timezone.now()
    scan = Scan.objects.create(operation=make_operation(), host=old.host)
    new = Resource.objects.create(
        kind="runtime", flavor="systemd", identity="b", name="client-b.service", host=old.host,
        state="adopted", first_seen=now, last_seen=now, first_scan=scan, last_scan=scan,
        attributes={"unit": "client-b.service", "addons_path": "/opt/client-b/addons",
                    "version": {"value": "18.0-of-b"}},
        derived={"isolation": "own", "members": []},
    )  # fmt: skip
    Relation.objects.create(kind="serves", source=new, target=db, basis=UNCONFIRMED, last_scan=scan)
    place = Resource.objects.get(kind="postgres_server")
    Relation.objects.create(
        kind="uses_server", source=new, target=place, basis="local", last_scan=scan
    )
    Resource.objects.filter(pk=old.pk).update(last_scan=scan)


def seen(api: Any, operation: Operation) -> str:
    """Everything a person reads of the operation and its backups."""
    rows = api.get(f"{BACKUPS}?operation={operation.pk}").json()["results"]
    details = [api.get(f"{BACKUPS}{row['id']}").json() for row in rows]
    assert details
    return str([rows, details, api.get(f"{OPERATIONS}{operation.pk}").json()])


def names_of_b(text: str) -> list[str]:
    return [name for name in OF_B if name in text]


def test_the_command_is_for_a_database_of_this_environment_only(env, world, ann):
    boss, db = make_admin(), database(env)
    operation = take(boss, env)
    verdict = start(operation, begin(operation)[0], not_allowed(), "execution_error")
    activities.finish(str(operation.pk), verdict["outcome"], verdict["reason"])
    address = f"{BACKUPS}{Backup.objects.get().pk}"
    assert "--unit odoo.service" in ann.get(address).json()["command"]
    to_b = {"environment": world.envs["B1-prod"].pk}
    change_resource(boss, db.pk, "edit", to_b)
    assert ann.get(address).json()["command"] == ""
    service_of_b(db)
    Resource.objects.filter(pk=db.pk).update(name="secret_b")
    assert not names_of_b(seen(ann, operation))
    change_resource(boss, db.pk, "edit", to_b)  # an administrator confirms the service
    assert not names_of_b(seen(ann, operation))
    assert ann.get(address).json()["command"] == ""


def test_a_database_that_moved_while_its_backup_waited(env, world, ann):
    boss, db = make_admin(), database(env)
    name = db.name
    operation = take(boss, env)
    change_resource(boss, db.pk, "edit", {"environment": world.envs["B1-prod"].pk})
    service_of_b(db)
    Resource.objects.filter(pk=db.pk).update(name="secret_b")
    with pytest.raises(ApplicationError):
        begin(operation)
    activities.finish(str(operation.pk), "failed", "the plan changed")
    row = Backup.objects.get()
    assert (row.database_name, row.release, row.odoo_version) == (name, "", "")
    assert not names_of_b(seen(ann, operation))


def test_another_service_took_the_database_while_its_backup_waited(env, ann):
    """The database is still this client's, and nobody has said whose the service is."""
    operation = take(make_admin(), env)
    service_of_b(database(env))
    with pytest.raises(ApplicationError):
        begin(operation)
    activities.finish(str(operation.pk), "failed", "the plan changed")
    row = Backup.objects.get()
    assert (row.release, row.odoo_version) == ("", "")
    assert not names_of_b(seen(ann, operation))


def test_the_second_database_moved_during_the_backup_of_the_first(env, world, ann):
    boss, second = make_admin(), second_database(env)
    operation = take(boss, env)
    steps = begin(operation)
    start(operation, steps[0])
    change_resource(boss, second.pk, "edit", {"environment": world.envs["B1-prod"].pk})
    service_of_b(second)
    Resource.objects.filter(pk=second.pk).update(name="secret_b")
    assert not names_of_b(seen(ann, operation))
    assert end(operation, finished())["outcome"] == "succeeded"
    given = {k: steps[1][k] for k in ("step_id", "task_type", "args", "resource", "host_id")}
    with pytest.raises(ApplicationError):
        activities.run_agent_task(str(operation.pk), **given)
    activities.finish(str(operation.pk), "unsure", "the plan changed")
    assert Backup.objects.get(step_id="step-2").error == "not_run"
    assert not names_of_b(seen(ann, operation))
