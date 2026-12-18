"""Helpers moved out of test_u5c1_isolation.py (MOD1 part 4b)."""

from django.utils import timezone

from base.tenancy.models import Client, Environment
from base.tests.u5c1_isolation_helpers import acme as acme
from base.tests.u5c1_isolation_helpers import env, project
from discovery.derive import derive
from discovery.models import Relation, Resource, Scan
from fleet.agents.models import Host
from fleet.tests.agents_helpers import make_host, make_operation

K = Resource.Kind


R = Relation.Kind


class Site:
    """One host with a scan; resources and relations are added the way a scan would find them."""

    def __init__(self, host: Host | None = None) -> None:
        self.host = host or make_host()
        self.scan = Scan.objects.create(
            operation=make_operation(), host=self.host, state=Scan.State.SUCCEEDED
        )

    def add(
        self, kind: str, name: str, env: Environment | None = None, state: str = "adopted"
    ) -> Resource:
        now = timezone.now()
        return Resource.objects.create(
            kind=kind, identity=f"{self.host.pk}:{name}", name=name, host=self.host,
            environment=env, state=state, first_seen=now, last_seen=now,
            flavor="systemd" if kind == K.RUNTIME else "",
            first_scan=self.scan, last_scan=self.scan,
        )  # fmt: skip

    def link(self, kind: str, source: Resource, target: Resource) -> None:
        Relation.objects.create(
            kind=kind, source=source, target=target, basis="t", last_scan=self.scan
        )

    def runtime(self, name: str, *databases: Resource, server: Resource | None = None) -> Resource:
        runtime = self.add(K.RUNTIME, name)
        for db in databases:
            self.link(R.SERVES, runtime, db)
        if server:
            self.link(R.USES_SERVER, runtime, server)
        return runtime

    def database(
        self,
        name: str,
        env: Environment | None,
        server: Resource | None = None,
        state: str = "adopted",
    ) -> Resource:
        db = self.add(K.DATABASE, name, env, state)
        if server:
            self.link(R.ON_SERVER, db, server)
        return db


def pg_two_environments(acme: Client, *, same_project: bool = True, other_host: bool = False):
    """A PostgreSQL server holding a database of two environments, each served by a runtime."""
    erp = project(acme, "erp")
    e1 = env(erp, "prod", "production")
    e2 = env(erp if same_project else project(acme, "shop"), "stage")
    site = Site()
    server = site.add(K.POSTGRES_SERVER, "pg:5432")
    d1, d2 = site.database("d1", e1, server), site.database("d2", e2, server)
    r1 = site.runtime("odoo-1", d1, server=server)
    r2 = site.runtime("odoo-2", d2, server=server)
    if other_host:  # the second runtime lives on another host; the server's scan related it
        Resource.objects.filter(pk=r2.pk).update(host=make_host())
    derive(site.scan, [server, r1, r2])
    return site, server, (e1, e2)
