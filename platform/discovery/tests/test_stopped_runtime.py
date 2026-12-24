"""A stopped, adopted Odoo stays known: its links and isolation survive the scans, so it can be
started again. Without a main process the agent reports no configuration, no database."""

import copy
from typing import Any

import pytest

from base.tenancy.models import Client, Environment, Project
from base.tests.discovery_ingest_helpers import outputs
from discovery import adoption
from discovery.derive import rederive_servers
from discovery.ingest import ingest
from discovery.models import DriftProposal, Relation, Resource, Scan
from fleet.operations.actions import ACTIONS, needs_approval
from fleet.tests.agents_helpers import make_host, make_operation

pytestmark = pytest.mark.django_db
Data = dict[str, dict[str, Any]]
UNIT, DATABASE, CONFIG = "odoo18.service", "acme_prod", "/opt/acme/odoo.conf"


def running() -> Data:
    return outputs("debian", "odoo_files-mirrored")


def without_config(data: Data, path: str) -> None:
    configs = data["discover.odoo_files"]["configs"]
    configs["items"] = [c for c in configs["items"] if c["path"] != path]


def units(data: Data) -> dict[str, dict[str, Any]]:
    return {u["unit"]: u for u in data["discover.systemd"]["units"]["items"]}


def stopped(state: str = "inactive") -> Data:
    """What the agent sends for a unit without a main process: no `process`, so no configuration."""
    data = running()
    unit = units(data)[UNIT]
    del unit["process"]
    unit.update(active_state=state, sub_state="dead", main_pid=0)
    without_config(data, CONFIG)
    return data


def renamed(data: Data, name: str) -> Data:
    units(data)[UNIT]["unit"] = name
    return data


def unlisted(name: str) -> Data:
    data = running()
    listed = data["discover.systemd"]["units"]
    listed["items"] = [u for u in listed["items"] if u["unit"] not in (UNIT, name)]
    without_config(data, CONFIG)
    return data


class Server:
    """One server with an adopted Odoo that serves the database of one staging environment."""

    def __init__(self, first: Data, runtime: str = UNIT, database: str = DATABASE) -> None:
        self.host = make_host("debian")
        self.scan(first)
        client = Client.objects.create(name="Acme", slug="acme")
        project = Project.objects.create(client=client, name="Acme")
        self.env = Environment.objects.create(
            project=project, client=client, name="stg", kind="staging"
        )
        self.runtime = Resource.objects.get(kind="runtime", name=runtime)
        self.database = Resource.objects.get(kind="database", name=database)
        Resource.objects.filter(pk=self.database.pk).update(state="adopted", environment=self.env)
        Resource.objects.filter(pk=self.runtime.pk).update(state="adopted")
        self.scan(first)

    def scan(self, data: Data) -> Scan:
        scan = Scan.objects.create(operation=make_operation(), host=self.host)
        return ingest(scan, copy.deepcopy(data))

    @property
    def target(self) -> list[dict[str, Any]]:
        return [{"type": "environment", "id": self.env.pk}]

    def start_plan(self) -> list[dict[str, Any]]:
        return ACTIONS["core.service.start"].plan(self.target, {}, self.host.created_by)


@pytest.mark.parametrize("state", ["inactive", "failed", "activating"])
def test_a_stopped_service_can_be_started_after_two_scans(state):
    server = Server(running())
    server.runtime.refresh_from_db()
    assert server.runtime.derived["isolation"] == "own"
    server.scan(stopped(state))
    last = server.scan(stopped(state))
    assert [step["args"]["unit"] for step in server.start_plan()] == [UNIT]
    server.runtime.refresh_from_db()
    assert server.runtime.status["active_state"] == state and server.runtime.last_scan == last
    assert server.runtime.derived["isolation"] == "own"
    assert server.runtime.derived["databases"] == [DATABASE]
    assert server.runtime.attributes["config_path"] == CONFIG
    assert not DriftProposal.objects.exists()
    assert not needs_approval("core.service.start", server.target)  # staging, still `own`


def test_the_postgresql_server_of_a_stopped_service_keeps_its_members():
    server = Server(running())
    server.scan(stopped())
    postgres = Relation.objects.get(source=server.runtime, kind="uses_server").target
    before = postgres.derived
    assert [m["environment"] for m in before["members"]] == [server.env.pk]
    seen = Resource.objects.get(pk=postgres.pk).last_seen
    rederive_servers(Resource.objects.get(pk=server.database.pk))  # what an assignment does
    server.runtime.refresh_from_db()
    postgres.refresh_from_db()
    assert postgres.derived == before and server.runtime.derived["isolation"] == "own"
    assert postgres.last_seen == seen


def test_a_stopped_service_whose_databases_get_another_environment_becomes_shared():
    data = running()
    server = Server(data, "odoo19.service", "acme_main")
    unit = units(data)["odoo19.service"]
    path = unit.pop("process")["config_path"]
    unit.update(active_state="inactive", sub_state="dead", main_pid=0)
    without_config(data, path)
    server.scan(data)
    other = Environment.objects.create(
        project=server.env.project, client=server.env.client, name="prod", kind="production"
    )
    beta = Resource.objects.get(kind="database", name="beta_prod")
    Resource.objects.filter(pk=beta.pk).update(environment=other)
    server.scan(data)
    server.runtime.refresh_from_db()
    assert server.runtime.derived["isolation"] == "needs_separation"


def test_a_unit_without_odoo_in_its_name_is_not_gone_while_it_is_stopped():
    name = "erp.service"
    server = Server(renamed(running(), name), name)
    Resource.objects.filter(pk=server.runtime.pk).update(
        status={"active_state": "inactive", "sub_state": "dead", "main_pid": 0}
    )
    server.scan(unlisted(name))
    server.scan(unlisted(name))
    assert not DriftProposal.objects.exists()
    assert [step["args"]["unit"] for step in server.start_plan()] == [name]


def test_a_running_unit_that_is_no_longer_listed_is_still_reported():
    name = "erp.service"
    server = Server(renamed(running(), name), name)
    server.scan(unlisted(name))
    (proposal,) = DriftProposal.objects.all()
    assert proposal.changes == {"present": {"from": True, "to": False}}


@pytest.mark.parametrize("state", ["exited", "created", "dead"])
def test_an_exited_container_keeps_its_links_and_raises_no_proposal(state):
    server = Server(running(), "shop/odoo", "shop")
    data = running()
    containers = data["discover.compose"]["containers"]["items"]
    odoo = next(c for c in containers if (c["project"], c["service"]) == ("shop", "odoo"))
    odoo.update(state=state, ports=[{"ip": "", "private": 8069, "public": 0, "type": "tcp"}])
    odoo["networks"] = []  # Docker reports neither for a container that does not run
    server.scan(data)
    last = server.scan(data)
    server.runtime.refresh_from_db()
    assert server.runtime.status["state"] == state and server.runtime.last_scan == last
    assert server.runtime.derived["isolation"] == "own"
    assert not DriftProposal.objects.exists()


def test_a_running_service_that_lost_a_database_does_not_keep_it():
    server = Server(running())
    data = running()
    configs = data["discover.odoo_files"]["configs"]["items"]
    config = next(c for c in configs if c["path"] == CONFIG)
    config["database_candidates"]["items"] = []
    del config["fields"]["db_name"]  # the agent lists every database that the file names
    config["fields"]["http_port"] = "8070"
    server.scan(data)
    server.runtime.refresh_from_db()
    assert server.runtime.derived["databases"] == []
    (proposal,) = DriftProposal.objects.filter(resource=server.runtime)
    assert proposal.changes == {
        "db_name": {"from": DATABASE, "to": None},
        "http_port": {"from": "8069", "to": "8070"},
    }


def test_a_stopped_candidate_behaves_as_before():
    server = Server(running())
    Resource.objects.filter(pk=server.runtime.pk).update(state="candidate")
    server.scan(stopped())
    server.runtime.refresh_from_db()
    assert server.runtime.derived["databases"] == []
    assert "config_path" not in server.runtime.attributes


def test_a_changed_service_is_compared_again_when_it_runs():
    server = Server(running())
    server.scan(stopped())
    data = running()
    configs = data["discover.odoo_files"]["configs"]["items"]
    next(c for c in configs if c["path"] == CONFIG)["fields"]["http_port"] = "8070"
    server.scan(data)
    (proposal,) = DriftProposal.objects.all()
    assert proposal.changes == {"http_port": {"from": "8069", "to": "8070"}}
    assert adoption.S.ADOPTED == Resource.objects.get(pk=server.runtime.pk).state
