"""Guided adoption into a new project needs Add clients and projects beside Adopt databases;
a new environment in a project that exists stays as it was."""

from typing import Any

import pytest

from base.accounts.models import PersonCapability, User
from base.tenancy.models import Project
from base.tests.invitations_grants_helpers import api_as

from .discovery_adoption_helpers import Ctx, res
from .discovery_adoption_helpers import c as c

pytestmark = pytest.mark.django_db
RES = "/api/v1/models/discovery.resource"


def found_by(c: Ctx) -> User:
    """A developer of client A who may adopt, after A uses the server the items are on."""
    adopted = c.post(
        c.admin_api, res("database", "acme_staging"), "accept", {"environment": c.env_a.pk}
    )
    assert adopted.status_code == 200, adopted.content
    return c.adopter("scoped", c.a)


def into(user: User, project: Any, key: str = "one") -> Any:
    body = {
        "resources": [res("database", "acme_main").pk],
        "environment": {"project": project, "stage": "production", "name": "Live"},
        "acknowledge": True,  # one Odoo service then serves two environments
    }
    url = f"{RES}/actions/adopt-many"
    return api_as(user).post(url, body, format="json", HTTP_IDEMPOTENCY_KEY=key)


def test_a_new_project_takes_both_permissions(c: Ctx):
    user = found_by(c)
    own = PersonCapability.objects.create(user=user, capability="add_clients", level="none")
    new = {"name": "Shop", "client": c.a.pk}
    assert into(user, new).status_code == 403
    assert not Project.objects.filter(name="Shop").exists()
    own.delete()
    response = into(user, new, "two")
    assert response.status_code == 200, response.content
    assert Project.objects.get(name="Shop").environments.get().name == "Live"
    assert res("database", "acme_main").state == "adopted"


def test_a_new_environment_in_an_existing_project_stays_closed_to_the_adder(c: Ctx):
    user = found_by(c)
    project = c.env_a.project
    assert into(user, {"name": "Shop", "client": c.a.pk}).status_code == 200
    response = into(user, project.pk, "two")
    assert response.status_code == 403, response.content
    assert project.environments.count() == 1


def test_a_client_that_is_not_seen_answers_like_none(c: Ctx):
    user = found_by(c)
    hidden = into(user, {"name": "Shop", "client": c.b.pk})
    none = into(user, {"name": "Shop", "client": 987654}, "two")
    assert hidden.status_code == none.status_code == 400, (hidden.content, none.content)
    assert hidden.content.replace(str(c.b.pk).encode(), b"#") == none.content.replace(
        b"987654", b"#"
    )
    assert not Project.objects.filter(name="Shop").exists()
