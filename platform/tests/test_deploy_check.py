"""What SHISO does with a server's answer about one environment's Odoo (`core.deploy.check`): what
the operation keeps of it, how the operation ends, and the effects a deploy plan gets from it."""

import logging
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from base.audit.models import AuditEvent
from base.tests.invitations_grants_helpers import api_as
from discovery.models import Relation, Resource
from fleet.operations import services as operations
from fleet.operations.models import Operation
from server_config import services

from .deploy_check_helpers import (
    BEFORE,
    MARK,
    NOT_SET_UP,
    OTHER_DATABASE,
    OTHER_SERVICE,
    RELEASE,
    World,
    failed,
    take,
)

pytestmark = pytest.mark.django_db

SENTENCE = f"{OTHER_SERVICE} of Beta Trading runs as the same system user"
LIST = "/api/v1/models/operations.operation/"


@pytest.fixture
def world(monkeypatch) -> World:
    return World(monkeypatch)


def shared(world: World, *entries: str) -> dict[str, Any]:
    entries = entries or (f"service:{OTHER_SERVICE}", f"database:{OTHER_DATABASE}")
    return world.answer(shared=list(entries), shared_text=[SENTENCE for _ in entries])


def names_of_others(text: str) -> list[str]:
    return [n for n in (OTHER_SERVICE, OTHER_DATABASE, "Beta Trading") if n in text]


def detail(user: Any, operation: Operation) -> str:
    response = api_as(user).get(f"{LIST}{operation.pk}")
    assert response.status_code == 200, response.content
    return str(response.content.decode())


def kept(operation: Operation) -> dict[str, Any]:
    assert operation.result is not None, "the operation kept nothing of the answer"
    return dict(operation.result["output"])


def effects_of(operation: Operation) -> dict[str, dict[str, Any]]:
    effects = services.plan_effects(kept(operation))
    by = {effect["what"]: effect for effect in effects}
    assert len(by) == len(effects)
    return by


# --- the step --------------------------------------------------------------------------------


def test_the_check_is_one_reading_step(world):
    step = services.request_check(take(world, world.env), world.wanted())
    assert step["task_type"] == "core.deploy.check"
    assert step["args"] == {"unit": f"shiso-job-deploy-e{world.env.pk}.service"}
    assert step["host_id"] == world.c.host.pk
    assert step["step_id"] and step["resource"]
    assert "watch" not in step


def test_a_check_succeeds_and_keeps_what_it_says_about_this_environment(world):
    """Holds already for the end and the folders (the whole answer is stored today)."""
    operation, verdict = world.check()
    assert (verdict["outcome"], operation.state) == ("succeeded", Operation.State.SUCCEEDED)
    assert kept(operation)["result"] == "checked"
    assert kept(operation)["addons_path"] == BEFORE


# --- names of other clients ------------------------------------------------------------------


def test_the_operation_stores_no_name_of_another_clients_service_or_database(world):
    operation, _ = world.check(shared(world))
    assert kept(operation)["result"] == "checked"
    assert names_of_others(str(operation.result)) == []


def test_no_answer_about_the_operation_names_the_others(world):
    operation, _ = world.check(shared(world))
    for user in (world.developer(), world.admin):
        assert names_of_others(detail(user, operation)) == []
    assert (
        names_of_others(
            str(list(AuditEvent.objects.filter(action__startswith="operation.").values()))
        )
        == []
    )


def test_a_person_of_another_client_does_not_see_the_check(world):
    """Holds already (no new route: the A01 sweep covers the ones there are)."""
    operation, _ = world.check(environment=world.other, output=world.answer(
        environment=str(world.other.pk), service=f"systemd:{OTHER_SERVICE}",
    ))  # fmt: skip
    api = api_as(world.developer())
    assert api.get(f"{LIST}{operation.pk}").status_code == 404
    text = api.get(LIST).content.decode()
    assert str(operation.pk) not in text and "/opt/acme/" not in text


# --- how the operation ends ------------------------------------------------------------------


def ended_failed(operation: Operation, verdict: dict[str, str]) -> None:
    assert verdict["outcome"] == "failed", verdict
    assert operation.state == Operation.State.FAILED
    assert not AuditEvent.objects.filter(action="operation.needs_attention").exists()


def test_a_refused_check_is_failed_with_the_servers_reason(world):
    reason = "odoo18.service runs as root; give it a user of its own"
    operation, verdict = world.check(world.refused(reason))
    ended_failed(operation, verdict)
    assert reason in verdict["reason"]


@pytest.mark.parametrize(
    "message",
    [
        NOT_SET_UP,
        "the deploy job ended: bad_list",
        "no answer from the deploy job (exit-code, exit status 1)\nthe deploy job ended: bad_state",
    ],
)
def test_a_check_that_broke_on_the_server_is_failed(world, message):
    """Holds already."""
    ended_failed(*world.check(**failed(message)))


def test_an_agent_that_does_not_know_the_check_is_failed(world):
    """Holds already."""
    ended_failed(*world.check(state="rejected", error="unsupported_type"))


def test_a_lost_check_is_failed(world):
    ended_failed(*world.check(silent=True))


PLANTED = "planted-by-the-server"


@pytest.mark.parametrize(
    "changes",
    [
        {"result": "fine"},
        {"result": None},
        {"environment": 41},
        {"environment_kind": [PLANTED]},
        {"service": {"name": PLANTED}},
        {"release": None},
        {"changed": PLANTED},
        {"shared": [1], "shared_text": [PLANTED]},
        {"shared": [f"service:{PLANTED}"] * 5000, "shared_text": [PLANTED] * 5000},
        {"addons_path": [["/srv/" + PLANTED]]},
        {"addons_path": ["/srv/" + PLANTED] * 5000},
        {"odoo_conf_fingerprint": {PLANTED: MARK}},
        {"addons_path_reason": PLANTED * 2000},
        {"result": "refused", "reason": PLANTED},  # lists come only with "checked"
    ],
    ids=lambda changes: "-".join(changes),
)
def test_an_answer_of_the_wrong_shape_cannot_be_read(world, changes):
    operation, verdict = world.check(world.answer(**changes), valid=False)
    ended_failed(operation, verdict)
    assert "cannot be read" in verdict["reason"].lower()
    assert PLANTED not in verdict["reason"]
    assert PLANTED not in str(operation.result)


def test_a_key_that_shiso_does_not_know_is_dropped(world):
    operation, verdict = world.check(world.answer(free_mb="1200", note=PLANTED))
    assert verdict["outcome"] == "succeeded"
    assert PLANTED not in str(operation.result) and "free_mb" not in str(operation.result)


# --- the file's mark -------------------------------------------------------------------------


@pytest.mark.parametrize("result", ["checked", "refused"])
def test_a_real_check_gives_the_mark_to_nobody(world, caplog, result):
    caplog.set_level(logging.DEBUG)
    output = (
        world.answer()
        if result == "checked"
        else world.refused("it runs as root", odoo_conf_fingerprint=MARK)
    )
    operation, verdict = world.check(output)
    digest = operations.latest_revision(operation).digest
    text = detail(world.admin, operation)
    assert MARK not in text
    assert MARK not in verdict["reason"]
    assert MARK not in str(list(AuditEvent.objects.values()))
    assert MARK not in caplog.text
    if MARK in str(operations.latest_revision(operation).content):
        assert digest not in text


# --- the effects of a deploy plan ------------------------------------------------------------


def test_the_effects_name_each_file_with_before_and_after(world):
    operation, _ = world.check()
    effects = effects_of(operation)
    link, conf = effects["release_link"], effects["addons_path"]
    assert set(effects) == {"release_link", "addons_path"}
    assert link["file"] == f"/opt/shiso/envs/{world.env.pk}/current"
    assert (link["before"], link["after"]) == ("", RELEASE)
    assert conf["file"] == "/opt/acme/odoo.conf"
    assert (conf["before"], conf["after"]) == (BEFORE, world.wanted()["addons_path"])
    assert conf["odoo_conf_fingerprint"] == MARK  # signing needs it
    for effect in effects.values():
        assert (effect["shared"], effect["unassigned"]) == ([], False)


@pytest.mark.parametrize("addons", [None, BEFORE], ids=["not-wanted", "the-same"])
def test_folders_that_stay_are_no_effect(world, addons):
    operation, _ = world.check(wanted={"release": RELEASE, "addons_path": addons})
    assert set(effects_of(operation)) == {"release_link"}


@pytest.mark.parametrize(
    "entries",
    [[f"service:{OTHER_SERVICE}"], [f"database:{OTHER_DATABASE}"], []],
    ids=["by-service", "by-database", "both"],
)
def test_shared_is_the_numbers_of_the_other_environments(world, entries):
    operation, _ = world.check(shared(world, *entries))
    for effect in effects_of(operation).values():
        assert (effect["shared"], effect["unassigned"]) == ([world.other.pk], False)
        assert names_of_others(str(effect)) == []


@pytest.mark.parametrize(
    "entry", ["unknown", "service:nobody.service", "database:nowhere", "something else"]
)
def test_what_cannot_be_placed_counts_as_unassigned(world, entry):
    operation, _ = world.check(shared(world, entry))
    for effect in effects_of(operation).values():
        assert effect["unassigned"] is True


def test_a_database_of_this_service_without_an_environment_counts_as_unassigned(world):
    runtime = Resource.objects.get(kind="runtime", name="odoo18.service")
    own = Resource.objects.get(kind="database", name="acme_prod")
    now = timezone.now()
    second = Resource.objects.create(
        kind="database", identity="second", name="second", host=own.host, state="adopted",
        first_seen=now, last_seen=now, first_scan=own.last_scan, last_scan=own.last_scan,
    )  # fmt: skip
    Relation.objects.create(
        kind="serves", source=runtime, target=second, basis="t", last_scan=runtime.last_scan
    )
    operation, _ = world.check()
    for effect in effects_of(operation).values():
        assert effect["unassigned"] is True


# --- folders that SHISO cannot change --------------------------------------------------------

WHY = "addons_path is set in the start command of odoo18.service"


def fixed_folders(world: World) -> dict[str, Any]:
    """What the agent sends then: the reason, empty lists and no mark."""
    answer = world.answer(addons_path=[], addons_path_reason=WHY)
    del answer["odoo_conf_fingerprint"]
    return answer


def test_a_server_whose_folders_cannot_change_can_still_be_deployed_to(world):
    operation, verdict = world.check(fixed_folders(world), wanted=world.wanted(addons=False))
    assert verdict["outcome"] == "succeeded"
    assert world.readiness().ready is True
    assert set(effects_of(operation)) == {"release_link"}


def test_other_folders_are_then_refused_with_the_servers_reason(world):
    operation, _ = world.check(fixed_folders(world))
    output = kept(operation)
    with pytest.raises(ValidationError) as refusal:
        services.plan_effects(output)
    assert WHY in str(refusal.value)


def test_a_refused_check_gives_no_effects_but_its_reason(world):
    operation, _ = world.check(world.refused("it runs as root", odoo_conf_fingerprint=MARK))
    output = kept(operation)
    with pytest.raises(ValidationError) as refusal:
        services.plan_effects(output)
    assert "it runs as root" in str(refusal.value)
    assert MARK not in str(refusal.value)
