"""A server that says no is never shown as a success, and "Outdated" says the next step to the
person who can take it."""

from typing import Any

import pytest

from base.tests.invitations_grants_helpers import api_as
from fleet.operations.models import Operation
from server_config.models import EnvironmentSetup
from tests.deploy_check_helpers import World
from tests.test_environment_setup_screens import page, said, state, url
from tests.test_server_heartbeat import OTHER_KEY
from tests.test_server_setup import applied, developer, looked, world
from tests.test_setup_words import allowed, operation_of

pytestmark = pytest.mark.django_db
__all__ = ["allowed", "world"]

NO = {"result": "refused", "reason": "it runs as root"}
GEAR = "Choose Server setup… in the gear menu."
ALLOW = "Open the server and choose Allow operations…"
OTHERS = "This Odoo's code can also reach 2 things of others."


@pytest.mark.parametrize("refusing", [looked, applied])
def test_a_refusal_reads_refused_and_the_stored_status_stays(allowed: World, refusing: Any) -> None:
    applied(allowed, {"result": "done"})
    operation = refusing(allowed, NO)
    stored = Operation.objects.values_list("status", flat=True).get(pk=operation.pk)
    found = operation_of(allowed, operation)
    assert found["status_look"] == {"label": "Refused", "tone": "warning", "icon": "warning"}
    assert found["status"] == stored
    assert found["steps"][-1]["status_look"]["label"] == "Refused"
    seen = page(allowed, developer(allowed))  # a person of the project: the word, no reason
    assert seen["summary"]["latest_operation"]["status_look"]["label"] == "Refused"
    assert NO["reason"] not in str(seen)


def test_an_answer_that_is_no_refusal_keeps_its_word(allowed: World) -> None:
    found = operation_of(allowed, looked(allowed))
    assert found["status_look"]["label"] == "Succeeded"


def test_outdated_says_the_next_step_before_what_else_is_reached(allowed: World) -> None:
    looked(allowed, {"result": "ready", "text": [], "others": 2})
    applied(allowed, {"result": "done"})
    said(allowed, [])
    said(allowed, [OTHER_KEY])
    assert state(allowed) == f"Outdated: the server has an old key of SHISO. {ALLOW} {OTHERS}"


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"unit": "odoo17.service"}, "it was set up for another Odoo service"),
        ({"environment_kind": "development"}, "it was set up for another kind of environment"),
    ],
)
def test_every_other_reason_leads_to_the_gear(allowed: World, change: Any, reason: str) -> None:
    applied(allowed, {"result": "done"})
    EnvironmentSetup.objects.update(**change)
    assert state(allowed) == f"Outdated: {reason}. {GEAR}"


@pytest.mark.parametrize("levels", [{}, {"manage_servers": "all"}])
def test_who_is_not_offered_the_action_reads_the_state_alone(allowed: World, levels: Any) -> None:
    applied(allowed, {"result": "done"})
    EnvironmentSetup.objects.update(environment_kind="development")
    found = page(allowed, developer(allowed, **levels))
    assert found["server_setup"] == "Outdated: it was set up for another kind of environment"


def test_a_database_is_named_after_what_is_set_up_for_it(allowed: World) -> None:
    given = api_as(allowed.admin).post(url(allowed, "set_up_server")).json()
    assert given["services"][0]["parts"][0]["ready_label"] == "Backups of"
