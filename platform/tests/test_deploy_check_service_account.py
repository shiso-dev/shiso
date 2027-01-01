"""A service account is refused the check before a deploy, also with the role of a person who may
start one."""

from typing import Any

import pytest

from base.accounts.models import Grant, Role
from base.accounts.services import create_service_account
from tests.test_deploy_check_run import Deploys, rows, world  # noqa: F401  (a fixture)

pytestmark = pytest.mark.django_db


def test_a_service_account_never_checks_a_deploy(world: Deploys) -> None:  # noqa: F811
    account: Any = create_service_account(world.admin, world.admin, "bot")
    Grant.objects.create(user=account, role=Role.objects.get(key="developer"), client=world.c.a)
    before = rows()
    answer = world.ask(account)
    assert answer.status_code in (400, 401, 403, 404), answer.content
    assert rows() == before
    # the same role lets a person check: it is the account that is refused
    assert world.ask(world.person("developer", world.c.a)).status_code == 201
