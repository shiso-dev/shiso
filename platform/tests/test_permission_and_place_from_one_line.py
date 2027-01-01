"""An Administrator line reaches everything, but it lends that reach to no permission its role
does not hold: the permission and the place still come from one line."""

import pytest

from base.accounts.authority import AuthorityContext
from base.accounts.models import PersonCapability, RoleCapability
from base.tests.authority_helpers import api_as, grant, make_user
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import make_admin
from fleet.tests.agents_helpers import make_host
from mail import clear_history
from source.models import Repository

pytestmark = pytest.mark.django_db


def role_holds(permission: str, level: str) -> None:
    rows = RoleCapability.objects.filter(role__key="administrator", capability=permission)
    rows.update(level=level) if level else rows.delete()


def test_a_repository_is_changed_only_at_the_client_of_the_line_that_gives(world):  # noqa: F811
    admin = make_admin("boss")
    grant(admin, "developer", client=world.a)
    role_holds("manage_source", "")
    for project, status in ((world.a1, 200), (world.b1, 403)):
        repository = Repository.objects.create(
            project=project, address=f"git@git.example.com:acme/{project.name}.git",
            host="git.example.com", path=project.name,
        )  # fmt: skip
        url = f"/api/v1/models/source.repository/{repository.pk}"
        response = api_as(admin).patch(url, {"use": "submodule"}, format="json")
        assert response.status_code == status, response.content


def test_the_page_shows_what_counts_on_a_server_without_view_projects(world):  # noqa: F811
    user = make_user("cleaner")
    grant(user, "developer", client=world.a)
    for permission, level in (("view_inventory", "none"), ("mail_clear_history", "all")):
        PersonCapability.objects.create(user=user, capability=permission, level=level)
    response = api_as(make_admin("boss")).get(f"/api/v1/models/accounts.user/{user.pk}")
    lines = {row["capability"]: row["lines"][0] for row in response.json()["permissions"]}
    assert lines["mail_clear_history"]["effective_level"] == "all"
    assert clear_history.check(AuthorityContext.for_user(user), make_host()) is None
