"""A page that asks often keeps the person's context of a capability. It gets the same answer as
asking anew, also for an action where "Can request" is enough or production has its own right."""

# ruff: noqa: F811
from functools import partial

import pytest

from base.accounts.authority import AuthorityContext
from base.tests.authority_helpers import grant
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import make_user
from base.tests.operations_helpers import env_target
from fleet.operations import services
from fleet.operations.actions import ACTIONS

pytestmark = pytest.mark.django_db
KINDS = [
    kind
    for kind, action in ACTIONS.items()
    if action.request_is_enough or action.production_capability or action.can_be_requested
]
ROLES = ("developer", "functional_consultant", "operations", "administrator")


def test_there_are_such_actions() -> None:
    assert any(ACTIONS[k].request_is_enough and ACTIONS[k].production_capability for k in KINDS)


@pytest.mark.parametrize("role", ROLES)
def test_a_kept_context_answers_as_a_new_one(world, role) -> None:
    person = make_user(f"paths-{role}")
    grant(person, role, client=None if role == "administrator" else world.a)
    held = partial(AuthorityContext.for_user, person)
    answers = set()
    for kind in KINDS:
        for env in ("A1-stg", "A1-prod", "B1-stg"):
            capability, targets = str(ACTIONS[kind].capability), [env_target(world.envs[env])]
            anew = services.holds_capability(person, capability, kind, targets)
            kept = services.holds_capability(person, capability, kind, targets, held=held)
            assert kept == anew, (kind, env)
            answers.add(anew)
    if role in ("developer", "administrator"):  # else both ways might just always say no
        assert True in answers
