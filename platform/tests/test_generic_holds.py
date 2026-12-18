"""One generic answer to "does this person hold permission P at level L" (MOD3 part 3).

(a) `ctx.holds` equals what `can_discover_hosts` answered, for the seven people, for a service
account whose owner lacks the permission, and for another permission at each level; (b) `base`
Python code names no `discover_hosts`; (c) it names no permission key declared outside `base`.
The access answers of the seven people stay in `test_access_all_models.py`.
"""

import re
from pathlib import Path

import pytest
from django.conf import settings

from base.accounts import permission_files
from base.accounts.authority import AuthorityContext
from base.accounts.level_sets import LEVEL_LABELS
from base.accounts.models import Grant, PersonCapability, Role, User
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import make_user
from tests import access_world, rules_world

BASE = Path(__file__).resolve().parents[1] / "base"
# What `can_discover_hosts` answered for each person before this part.
DISCOVERS = {
    "administrator": True,
    "developer": False,
    "functional_consultant": False,
    "nobody": False,
    "service_account": False,  # its owner (an administrator) limits nothing; its role lacks it
    "discoverer": True,
    "adder": False,
}


def holds(user: User, permission: str, level: str) -> bool:
    return AuthorityContext.for_user(user).holds(permission, level)


@pytest.mark.django_db
def test_the_generic_answer_equals_the_old_discover_hosts_flag_for_the_seven_people(world):  # noqa: F811
    who = rules_world.people(world)
    who["adder"] = access_world.adder(world)
    assert {name: holds(user, "discover_hosts", "all") for name, user in who.items()} == DISCOVERS


@pytest.mark.django_db
def test_a_service_account_holds_only_what_it_and_its_owner_hold(world):  # noqa: F811
    owner = make_user("hold-owner")
    Grant.objects.create(user=owner, role=Role.objects.get(key="developer"), client=world.a)
    service = User.objects.create(
        username="hold-svc", is_service_account=True, service_account_owner=owner, is_active=True
    )
    Grant.objects.create(user=service, role=Role.objects.get(key="developer"), client=world.a)
    PersonCapability.objects.create(user=service, capability="discover_hosts", level="all")
    assert not holds(service, "discover_hosts", "all")  # its owner lacks it
    PersonCapability.objects.create(user=owner, capability="discover_hosts", level="all")
    assert holds(service, "discover_hosts", "all")
    PersonCapability.objects.filter(user=service).delete()
    assert not holds(service, "discover_hosts", "all")  # now the service account lacks it


@pytest.mark.django_db
@pytest.mark.parametrize("given", ["none", "assigned", "all"])
@pytest.mark.parametrize("asked", ["assigned", "all"])
def test_another_permission_is_answered_at_each_level(world, given, asked):  # noqa: F811
    user = make_user(f"hold-{given}-{asked}")
    Grant.objects.create(user=user, role=Role.objects.get(key="developer"), client=world.a)
    PersonCapability.objects.create(user=user, capability="view_logs", level=given)
    ranks = list(LEVEL_LABELS)
    assert holds(user, "view_logs", asked) is (ranks.index(given) >= ranks.index(asked))


def sources() -> list[Path]:
    return [
        p
        for p in BASE.rglob("*.py")
        if not {"tests", "migrations", "__pycache__"} & set(p.relative_to(BASE).parts)
    ]


def test_base_names_no_discover_hosts():
    found = [p.name for p in sources() if re.search(r"discover_hosts", p.read_text("utf-8"))]
    assert found == []


def test_base_names_no_permission_declared_outside_base():
    modules = list(settings.SHISO_MODULES)
    own = permission_files.read([m for m in modules if m.name == "base"], whole=False)
    others = set(permission_files.read(modules).permissions) - set(own.permissions)
    assert {"discover_hosts", "adopt_inventory", "add_servers"} <= others
    text = {p: p.read_text("utf-8") for p in sources()}
    found = {
        (p.name, key) for key in others for p, t in text.items() if re.search(rf"\b{key}\b", t)
    }
    assert found == set()
