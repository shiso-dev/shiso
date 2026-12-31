"""The bell, the inbox and the lists name no project the person may not see."""

# ruff: noqa: F811  (the fixtures `world` and `named` are named by the functions here)

from types import SimpleNamespace
from typing import Any

import pytest

from base.tenancy.models import Project
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.operations_helpers import env_target
from fleet.operations.models import Operation
from fleet.tests.operations_helpers import create
from mail.models import Channel, Message, Notification
from monitoring.tests.alerts_helpers import make_incident
from tests.test_search_operation_names import THEIRS, named, person  # noqa: F401

pytestmark = pytest.mark.django_db
INBOX = "/api/v1/models/mail.notification/"
HIDDEN = "Borealis project"


def told(user: Any, model: str, record: Any, author: Any) -> None:
    message = Message.objects.create(
        model=model, record_id=str(record.pk), kind=Message.Kind.NOTE, author=author, body="x"
    )
    Notification.objects.create(message=message, person=user, channel=Channel.BELL)


def read(user: Any, url: str) -> Any:
    answer = api_as(user).get(url)
    assert answer.status_code == 200, answer.content
    return answer


def test_an_operation_names_only_the_visible_project(named: SimpleNamespace) -> None:
    admin = make_admin()
    mine, theirs = named.envs["A1-stg"], named.envs["B1-stg"]
    Project.objects.filter(pk=theirs.project_id).update(name=HIDDEN)
    operation = create(admin, [env_target(mine)], "stored")
    Operation.objects.filter(pk=operation.pk).update(targets=[env_target(mine), env_target(theirs)])
    user = person("one-client", client=named.a)
    told(user, "operations.operation", operation, admin)
    (row,) = read(user, INBOX).json()["results"]
    assert (row["record_context"], HIDDEN in str(row), THEIRS in str(row)) == (
        "Cedar project",
        False,
        False,
    )
    (listed,) = read(user, "/api/v1/models/operations.operation/").json()["results"]
    assert listed["project_name"] == "Cedar project"
    assert HIDDEN not in str(listed) and THEIRS not in str(listed)


def test_an_incident_of_another_client_shows_nothing(named: SimpleNamespace) -> None:
    theirs = named.envs["B1-stg"]
    Project.objects.filter(pk=theirs.project_id).update(name=HIDDEN)
    incident = make_incident(environment=theirs, subject=f"{HIDDEN} / {THEIRS}")
    user = person("one-environment", environment=named.envs["A1-stg"])
    told(user, "monitoring.incident", incident, make_admin())
    assert read(user, INBOX).json()["results"] == []
    assert read(user, "/api/v1/models/monitoring.incident/").json()["results"] == []
    url = f"/api/v1/models/monitoring.incident/{incident.pk}"
    assert api_as(user).get(url).status_code == 404
