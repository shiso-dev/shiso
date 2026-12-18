"""Guided adoption creates a project and an environment; each is audited like any other create
(audit packet R3, D10)."""

import pytest

from base.audit.models import AuditEvent
from base.tests.u5c3a_helpers import ADOPT, post

from .discovery_adoption_helpers import Ctx, res
from .u5c3a_helpers import ids

pytestmark = pytest.mark.django_db


def test_adopting_into_a_new_project_and_environment_audits_both_creates():
    c = Ctx()
    spec = {"project": {"name": "Gamma", "client": c.a.pk}, "stage": "production", "name": "Live"}
    runtime = res("runtime", "odoo19.service").pk
    response = post(
        c.admin_api, ADOPT, resources=[*ids("acme_main", "acme_staging"), runtime], environment=spec
    )
    assert response.status_code == 200, response.content
    env_id = response.json()["environment"]["id"]
    created = AuditEvent.objects.filter(action__in=("project.created", "environment.created"))
    assert sorted(created.values_list("action", flat=True)) == [
        "environment.created",
        "project.created",
    ]
    assert str(env_id) in created.filter(action="environment.created").values_list(
        "target_id", flat=True
    )
