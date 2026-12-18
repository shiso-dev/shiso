"""Helpers moved out of test_discovery_adoption.py (MOD1 part 4b)."""

from typing import Any

import pytest

from base.accounts.models import Grant, Role, RoleCapability, User
from base.tenancy.models import Client, Environment, Project
from base.tests.discovery_adoption_helpers import DBS
from base.tests.discovery_ingest_helpers import outputs
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from discovery.ingest import ingest
from discovery.models import Resource, Scan
from fleet.agents.models import Host
from fleet.tests.agents_helpers import make_host, make_operation


def scan(host: Host, data: dict[str, Any] | None = None) -> Scan:
    data = data or outputs("debian", "odoo_files-mirrored")
    return ingest(Scan.objects.create(operation=make_operation(), host=host), data)


def res(kind: str, name: str) -> Resource:
    return Resource.objects.get(kind=kind, name=name)


class Ctx:
    def __init__(self) -> None:
        self.host = make_host("debian")
        self.scan_row = scan(self.host)
        self.a, self.b = (Client.objects.create(name=n, slug=n.lower()) for n in ("A", "B"))
        self.env_a, self.env_b = (self.env(c) for c in (self.a, self.b))
        self.admin = make_admin("boss")
        self.admin_api = api_as(self.admin)

    def env(self, client: Client) -> Environment:
        project = Project.objects.create(client=client, name=f"p-{client.slug}")
        return Environment.objects.create(
            project=project, client=client, name=f"e-{client.slug}", kind="staging"
        )

    def post(self, api: Any, resource: Resource, verb: str, body: dict[str, Any] | None = None):
        return api.post(
            f"/api/v1/models/discovery.resource/{resource.pk}/actions/{verb}",
            body or {},
            format="json",
        )

    def adopter(self, name: str, client: Client, level: str = "assigned") -> User:
        """A developer of `client` whose role an administrator raised to adopt (and, to review
        what scans found, to discover) at `level`."""
        for capability in ("adopt_inventory", "discover_hosts"):
            RoleCapability.objects.filter(role__key="developer", capability=capability).update(
                level="all" if capability == "discover_hosts" else level
            )
        user = make_user(name)
        Grant.objects.create(user=user, role=Role.objects.get(key="developer"), client=client)
        return user

    def adopt_f2(self) -> None:
        for name, env in zip(DBS, (self.env_a, self.env_a, self.env_b), strict=True):
            response = self.post(
                self.admin_api, res("database", name), "accept", {"environment": env.pk}
            )
            assert response.status_code == 200, response.content
        assert (
            self.post(self.admin_api, res("runtime", "odoo19.service"), "accept").status_code == 200
        )


@pytest.fixture
def c() -> Ctx:
    return Ctx()
