"""Helpers moved out of test_u5c2b.py (MOD1 part 4b)."""

from typing import Any

from base.tenancy.models import Client
from base.tests.u5c1_isolation_helpers import env, project
from discovery.derive import derive
from discovery.models import Resource, Scan
from fleet.operations.models import Operation
from fleet.tests.agents_helpers import make_agent

from .u5c1_isolation_helpers import K, Site


class Shared:
    """One live server with an Odoo service shared by two clients, one that is not, a PostgreSQL
    server and a proxy, one found item, and one rejected item that the workspace leaves out."""

    def __init__(self) -> None:
        self.acme = Client.objects.create(name="Acme", slug="acme")
        self.beta = Client.objects.create(name="Beta Foods", slug="beta")
        self.acme_project = project(self.acme, "Acme ERP")
        self.beta_project = project(self.beta, "Beta ERP")
        self.acme_prod = env(self.acme_project, "production", "production")
        self.acme_stg = env(self.acme_project, "staging")
        self.beta_prod = env(self.beta_project, "production", "production")
        self.site = Site()
        make_agent(host=self.site.host)  # a live agent: nothing is offline
        site = self.site
        self.pg = site.add(K.POSTGRES_SERVER, "pg-main")
        self.db_acme = site.database("acme_prod", self.acme_prod, self.pg)
        self.db_beta = site.database("beta_prod", self.beta_prod, self.pg)
        self.db_stg = site.database("acme_stg", self.acme_stg)
        self.mixed = site.runtime("odoo-mixed", self.db_acme, self.db_beta, server=self.pg)
        self.own = site.runtime("odoo-own", self.db_stg)
        self.proxy = site.add(K.ROUTE, "nginx")
        self.found = site.add(K.DATABASE, "found_db", state="candidate")
        self.rejected = site.add(K.RUNTIME, "old-odoo", state="rejected")
        derive(site.scan, Resource.objects.filter(host=site.host))
        for resource in (self.pg, self.mixed, self.own):
            resource.refresh_from_db()


def scan_by(host: Any, user: Any, state: str = "succeeded") -> Scan:
    operation = Operation.objects.create(
        principal=user, action_type="host.discover", action_version=1,
        idempotency_key=f"{user.pk}-{Scan.objects.count()}", request_hash="x", targets=[],
    )  # fmt: skip
    return Scan.objects.create(operation=operation, host=host, state=state)
