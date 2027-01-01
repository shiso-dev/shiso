"""The line under the name of an environment, the sentences of the service windows and what the
page of a failed operation says."""

# ruff: noqa: F811
from typing import Any

import pytest

from base.tests.authority_helpers import grant
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.view_engine import access
from discovery.models import Relation, Resource
from discovery.models.resource import UNCONFIRMED
from fleet.operations.models import Operation
from tests.test_planned_stops import BAD, Odoo
from tests.test_service_buttons import (
    ENVIRONMENTS,
    MODELS,
    answering,
    buttons,
    get,
    now_minute,
    sample,
    stopped,
)
from workflows.tests.service_control_helpers import one_connection as one_connection

pytestmark = pytest.mark.django_db


def state_of(user: Any, odoo: Odoo) -> Any:
    return get(user, f"{ENVIRONMENTS}/{odoo.env.pk}")["odoo_state"]


def seen(odoo: Odoo, unit: str, active: str) -> None:
    service = Resource.objects.get(name=unit)
    status = {**service.status, "active_state": active, "main_pid": 7 if active == "active" else 0}
    Resource.objects.filter(pk=service.pk).update(status=status)


def test_the_line_says_running_only_when_something_has_seen_it(world: Any) -> None:
    odoo = Odoo(world, "odoo-hr.service")
    answering(odoo)
    boss = make_admin()
    Resource.objects.filter(name="odoo-hr.service").update(status={})
    assert state_of(boss, odoo)["text"] == "Not checked yet"
    seen(odoo, "odoo-hr.service", "active")
    assert state_of(boss, odoo)["text"] == "Running"
    seen(odoo, "odoo-hr.service", "inactive")
    assert state_of(boss, odoo)["text"] == "Service stopped"


def test_one_of_two_stopped_is_named(world: Any) -> None:
    odoo = Odoo(world, "odoo-web.service", "odoo-jobs.service")
    answering(odoo)
    seen(odoo, "odoo-web.service", "active")
    seen(odoo, "odoo-jobs.service", "inactive")
    assert state_of(make_admin(), odoo)["text"] == "1 of 2 services stopped: odoo-jobs.service"


def test_a_probe_that_fails_still_names_the_one_that_is_down(world: Any) -> None:
    odoo = Odoo(world, "odoo-web.service", "odoo-jobs.service")
    answering(odoo)
    seen(odoo, "odoo-web.service", "active")
    seen(odoo, "odoo-jobs.service", "inactive")
    sample(odoo.env, **BAD)
    assert state_of(make_admin(), odoo)["text"] == "1 of 2 services stopped: odoo-jobs.service"


def test_a_good_restart_of_the_other_service_mends_nothing(world: Any) -> None:
    odoo = Odoo(world, "odoo-web.service", "odoo-jobs.service")
    answering(odoo)
    boss = make_admin()
    odoo.did("restart", now_minute() - 9, "odoo-web.service", end=Operation.State.FAILED)
    odoo.did("restart", now_minute() - 5, "odoo-jobs.service")
    assert state_of(boss, odoo)["text"] == "Restart failed"
    odoo.did("stop", now_minute() - 2, "odoo-web.service", end=Operation.State.NEEDS_ATTENTION)
    assert state_of(boss, odoo)["text"] == "Stop needs attention"


def test_a_failed_restart_stays_until_the_next_good_one(world: Any) -> None:
    odoo = Odoo(world, "odoo-hr.service")
    answering(odoo)
    seen(odoo, "odoo-hr.service", "active")
    boss = make_admin()
    odoo.did("restart", now_minute() - 9, end=Operation.State.FAILED)
    odoo.did("stop", now_minute() - 7, end=Operation.State.CANCELED)
    line = state_of(boss, odoo)
    assert (line["kind"], line["text"]) == ("failed", "Restart failed")
    assert line["href"].startswith("/operations/") and line["at"]
    odoo.did("restart", now_minute() - 2)
    assert state_of(boss, odoo)["text"] == "Running"


def test_stopped_on_purpose_says_who_and_when(world: Any) -> None:
    odoo = stopped(world, "odoo-hr.service")
    line = state_of(make_admin(), odoo)
    assert (line["kind"], line["text"]) == ("stopped_on_purpose", "Stopped on purpose")
    assert line["by"] and line["at"] and line["href"]


NOBODY = "Nobody can work in this Odoo"


@pytest.mark.parametrize(
    ("verb", "sentence"),
    [
        ("restart", f"{NOBODY} until it answers again."),
        (
            "stop",
            f"{NOBODY}, and its scheduled actions do not run, until somebody starts it. "
            "PostgreSQL keeps running. It may start again when the server restarts.",
        ),
        ("start", "People can work in this Odoo again once it answers."),
    ],
)
def test_the_window_says_what_people_notice_and_whose_it_is(
    world: Any, verb: str, sentence: str
) -> None:
    odoo = Odoo(world, "odoo-web.service", "odoo-jobs.service")
    answering(odoo)
    seen(odoo, "odoo-web.service", "active")
    seen(odoo, "odoo-jobs.service", "inactive")
    url = f"{ENVIRONMENTS}/{odoo.env.pk}/actions/{verb}"
    response = api_as(make_admin()).post(url, {}, format="json")
    assert response.status_code == 200, response.content
    said = response.json()
    assert said["consequence"] == sentence
    assert said["client"] == odoo.env.client.name
    states = {row["name"]: row["state"] for row in said["services"]}
    down = "stopped" if verb == "stop" else "stopped, will be started"
    assert states == {"odoo-web.service": "running", "odoo-jobs.service": down}


def test_a_halfway_restart_says_what_did_not_restart_and_what_was_not_touched(world: Any) -> None:
    from tests.test_service_control_ends import done, started, two_services
    from workflows import activities

    two_services(world)
    boss = make_admin()
    op, plan = started(boss, world)
    result = done(op, plan[0], "failed")
    activities.finish(str(op.pk), result["outcome"], result.get("reason", ""))
    note = get(boss, f"{MODELS}/operations.operation/{op.pk}")["failure_note"]
    assert "a.service did not restart" in note["text"]
    assert "b.service was not touched." in note["text"]
    assert {"a.service"} <= {link["label"] for link in note["links"]}


def test_a_database_with_assign_again_says_why(world: Any) -> None:
    odoo = Odoo(world, "odoo-hr.service")
    serves = Relation.objects.filter(source__name="odoo-hr.service", kind="serves")
    serves.update(basis=UNCONFIRMED)
    database = serves.get().target
    line = get(make_admin(), f"{MODELS}/discovery.resource/{database.pk}")["service_doubt"]
    assert "odoo-hr.service belongs to" in line["text"] and odoo.env.name in line["text"]


def test_set_up_on_server_is_in_the_gear_on_a_phone() -> None:
    found = {node["action"]: node for node in buttons("tenancy.Environment")}
    assert found["set_up_server"]["phone_menu"]


def test_a_failure_note_says_no_state_of_a_service_the_reader_may_not_see(
    world: Any, monkeypatch: Any
) -> None:
    from tests.test_service_control_ends import done, started, two_services
    from workflows import activities

    two_services(world)
    boss, reader = make_admin(), make_user("ops")
    grant(reader, "operations", client=world.a)
    op, plan = started(boss, world)
    result = done(op, plan[0], "failed")
    activities.finish(str(op.pk), result["outcome"], result.get("reason", ""))
    status = {"active_state": "active", "main_pid": 7}
    Resource.objects.filter(name="a.service").update(status=status)
    url = f"{MODELS}/operations.operation/{op.pk}"
    assert "last seen running" in get(boss, url)["failure_note"]["text"]
    rules = type(access.load())
    scoped = rules.scoped

    def without_services(self: Any, model: str, ctx: Any, *args: Any, **kwargs: Any) -> Any:
        found = scoped(self, model, ctx, *args, **kwargs)
        if model.lower() == "discovery.resource" and ctx.user_id == reader.pk:
            return found.exclude(kind="runtime")
        return found

    monkeypatch.setattr(rules, "scoped", without_services)
    note = get(reader, url)["failure_note"]
    assert "did not restart" in note["text"]
    assert "last seen" not in note["text"] and note["at"] is None
