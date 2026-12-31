"""Whose service it is, whatever happened before, in one table of orders.

One server, one place of a database (address and name), assigned to client A. A's Odoo service is
adopted. Then the events of a row happen; at the end an administrator accepts every service the last
scan found, and A's developer asks to stop A's environment. The last column says who has to speak
first: nobody (""), an administrator who assigns the database once more ("assign"), or an
administrator who accepts the changed place of the service ("accept"). Once is enough: after it two
more scans change nothing."""

from typing import Any

from base.accounts.models import RoleCapability
from base.tests.operations_helpers import env_target
from discovery.models import DriftProposal, Resource
from monitoring.tests.test_logs_known_server import Scanned, container
from tests.test_service_control_certain import ask, planned, refused
from tests.test_service_control_whose import act, log_sources, resolve

ADDRESS = "172.28.0.5"
# What one scan finds: (name of the service, its configuration file, whether it runs).
SCANS = {
    "a": [("odoo", "a", True)],
    "a stopped": [("odoo", "a", False)],
    "nothing": [],
    "other file": [("odoo", "b", True)],
    "other name": [("next", "next", True)],
    "a + other name": [("odoo", "a", True), ("next", "next", True)],
    "a stopped + other name": [("odoo", "a", False), ("next", "next", True)],
}


class Server:
    def __init__(self, world: Any, people: Any, kind: str) -> None:
        self.env, self.people, self.kind = world.envs["A1-stg"], people, kind
        self.scanned, self.last = Scanned(people), "a"
        self.scan("a")
        self.accept_services()
        assert self.assign("admin") == 200
        self.scan("a")
        RoleCapability.objects.filter(role__key="developer", capability="adopt_inventory").update(
            level="assigned"
        )  # A's people may take databases themselves

    def scan(self, seen: str) -> None:
        self.last, found = seen, SCANS[seen]
        hosts = {f: (ADDRESS, "odoo") for _, f, runs in found if runs or self.kind == "compose"}
        self.scanned.scan(
            [self._container(*x) for x in found if self.kind == "compose"], hosts,
            [self._unit(*x) for x in found if self.kind == "systemd"],
        )  # fmt: skip

    @staticmethod
    def _container(name: str, file: str, runs: bool) -> dict[str, Any]:
        out = container(f"{name}-odoo-1", name, "odoo")
        out["config"]["path_on_host"] = f"/{file}.conf"
        return {**out, "state": "running" if runs else "exited"}

    @staticmethod
    def _unit(name: str, file: str, runs: bool) -> dict[str, Any]:
        out = {"unit": f"{name}.service", "status": "ok"}
        if not runs:
            return {**out, "active_state": "inactive", "main_pid": 0}
        return {**out, "active_state": "active", "main_pid": 7,
                "process": {"config_path": f"/{file}.conf"}}  # fmt: skip

    @property
    def service(self) -> Resource:
        return Resource.objects.get(kind="runtime", name__startswith="odoo")

    @property
    def database(self) -> Resource:
        return Resource.objects.get(kind="database", name="odoo")

    def assign(self, who: str) -> int:
        database = self.database
        action = "edit" if database.state == "adopted" else "accept"
        return act(self.people[who], database, action, environment=self.env.pk)

    def accept_services(self) -> None:
        waiting = Resource.objects.filter(kind="runtime", state__in=["candidate", "rejected"])
        for runtime in waiting:
            assert act(self.people["admin"], runtime, "accept") == 200

    def accept_change(self) -> None:
        change = DriftProposal.objects.filter(state="open").latest("pk")
        assert resolve(self.people["admin"], change, "accept") == 200

    def happen(self, event: str) -> None:
        if event in SCANS:
            self.scan(event)
        elif event == "confirmed gone":
            self.accept_change()
            assert self.service.state == "gone"
        elif event == "released":
            assert act(self.people["admin"], self.service, "unadopt") == 200
        elif event == "rejected":
            assert act(self.people["admin"], self.service, "reject") == 200
        elif event == "database released":
            kept = self.database  # another one of A: A's people see what else is on its server
            kept.pk, kept.name, kept.identity = None, "kept", f"{kept.identity}-kept"
            kept._state.adding = True
            kept.save()
            assert act(self.people["admin"], self.database, "unadopt") == 200
        elif event == "accepted":
            self.accept_services()
        elif event == "assigned by A":
            assert self.assign("dev") == 200
        else:
            assert event == "assigned"
            assert self.assign("admin") == 200

    def stop(self, who: str = "dev") -> Any:
        return ask(self.people[who], env_target(self.env))

    def controlled(self) -> None:
        steps = planned(self.stop())
        assert {f"{k}:{v}" for s in steps for k, v in s.items()} == self.found()

    def found(self) -> set[str]:
        names = {name for name, _, _ in SCANS[self.last]}
        if self.kind == "compose":
            return {f"container:{name}-odoo-1" for name in names}
        return {f"unit:{name}.service" for name in names}


ORDERS = [
    # --- nothing that says it may be another client's: an ordinary server
    (["a"], ""),
    (["assigned", "a"], ""),
    (["a stopped", "a"], ""),
    (["nothing", "a"], ""),
    (["nothing", "assigned", "a"], ""),
    (["a stopped", "nothing", "a"], ""),
    (["a stopped", "nothing", "assigned", "a"], ""),
    # --- gone, confirmed, and the same names return
    (["nothing", "confirmed gone", "a"], "assign"),
    (["nothing", "confirmed gone", "other file"], "assign"),
    (["nothing", "confirmed gone", "assigned", "a"], "assign"),
    (["nothing", "confirmed gone", "assigned", "other file"], "assign"),
    (["nothing", "assigned", "confirmed gone", "other file"], "assign"),
    (["nothing", "confirmed gone", "other file", "assigned"], ""),
    # --- released, and the same names return
    (["released", "a"], "assign"),
    (["released", "other file"], "assign"),
    (["released", "nothing", "a"], "assign"),
    (["released", "nothing", "other file"], "assign"),
    (["released", "assigned", "a"], "assign"),
    (["released", "assigned", "other file"], "assign"),
    (["released", "a", "assigned", "a"], ""),
    (["released", "a", "assigned", "other file"], "assign"),
    (["released", "a", "assigned", "nothing", "a"], "assign"),
    (["released", "a", "assigned", "a stopped", "other file"], "assign"),
    (["released", "a stopped", "assigned", "other file"], "assign"),
    (["a stopped", "released", "assigned", "other file"], "assign"),
    (["released", "other file", "assigned"], ""),
    (["released", "accepted", "a"], "assign"),
    (["released", "accepted", "assigned", "a"], ""),
    (["released", "accepted", "assigned", "other file"], "accept"),
    # --- released and rejected, and the same names return
    (["released", "a", "assigned", "rejected", "nothing", "a"], "assign"),
    (["released", "a", "assigned", "rejected", "nothing", "other file"], "assign"),
    (["released", "a", "assigned", "rejected", "a"], ""),  # it never went away
    (["released", "a", "rejected", "nothing", "a", "assigned", "a"], ""),
    (["released", "a", "rejected", "nothing", "assigned", "a"], "assign"),
    (["released", "a", "assigned", "rejected", "nothing", "accepted", "a"], "assign"),
    (["released", "a", "assigned", "rejected", "accepted", "a"], ""),
    # --- still adopted, and the same names are found with another file
    (["other file"], "accept"),
    (["nothing", "other file"], "accept"),
    (["a stopped", "other file"], "accept"),
    (["nothing", "assigned", "other file"], "accept"),
    (["other file", "assigned"], "accept"),
    # --- a new service with another name
    (["other name"], "assign"),
    (["nothing", "other name"], "assign"),
    (["nothing", "assigned", "other name"], "assign"),
    (["nothing", "confirmed gone", "other name"], "assign"),
    (["nothing", "confirmed gone", "assigned", "other name"], "assign"),
    (["a stopped", "nothing", "other name"], "assign"),
    (["a stopped", "nothing", "assigned", "other name"], "assign"),
    (["released", "other name"], "assign"),
    (["released", "assigned", "other name"], "assign"),
    (["nothing", "other name", "assigned"], ""),
    (["a stopped", "nothing", "other name", "assigned"], ""),
    (["a + other name"], "assign"),
    (["a stopped + other name", "a + other name"], "assign"),
    (["a + other name", "assigned"], ""),
    (["a + other name", "assigned", "other name"], "assign"),
    (["nothing", "other name", "assigned", "a + other name"], "assign"),
    # --- two services of one client that are stopped, removed and made again
    (["a + other name", "accepted", "assigned", "nothing", "a + other name"], ""),
    (["a + other name", "accepted", "assigned", "a", "a + other name"], ""),
    (["a + other name", "accepted", "assigned", "a"], "assign"),
    (["a + other name", "accepted", "assigned", "a", "assigned"], ""),
    (["a + other name", "accepted", "assigned", "a", "assigned", "a + other name"], "assign"),
    (["a + other name", "assigned", "a", "a + other name"], "assign"),  # nobody accepted it yet
    # --- the database was released too, and A's own people take it again
    (["nothing", "confirmed gone", "database released", "assigned by A", "a"], "assign"),
    (["nothing", "confirmed gone", "database released", "assigned by A", "other name"], "assign"),
    (["released", "database released", "other file", "assigned by A"], "assign"),
    (["released", "database released", "other file", "assigned"], ""),
    (["nothing", "database released", "assigned", "other name"], "assign"),
]


def whose_service_it_is_after(
    world: Any, people: Any, kind: str, events: list[str], first: str
) -> None:
    server = Server(world, people, kind)
    for event in events:
        server.happen(event)
    server.accept_services()
    if first:
        for who in ("dev", "admin"):
            text = refused(server.stop(who), first, "administrator")
            assert "next" not in text and "odoo-1" not in text and ".service" not in text
        logs = {k.replace("odoo:", "unit:") for k in log_sources(people["dev"], server.env)}
        assert not server.found() <= logs, logs  # A's service that is away keeps its own log
        server.scan(server.last)
        refused(server.stop(), first)
        assert server.assign("dev") == 200  # A's own people cannot say it
        refused(server.stop(), first)
        server.accept_change() if first == "accept" else server.happen("assigned")
    for _ in range(3):
        server.controlled()
        server.scan(server.last)


def away_service_does_not_go_to_the_next_client(
    world: Any, people: Any, kind: str, released: bool
) -> None:
    """The database was given to B while A's service was away."""
    server, b = Server(world, people, kind), world.envs["B1-stg"]
    server.scan("nothing")
    database = server.database
    if released:
        assert act(people["admin"], database, "unadopt") == 200
    first = "accept" if released else "edit"
    assert act(people["admin"], database, first, environment=b.pk) == 200
    server.scan("a")
    refused(ask(people["admin"], env_target(b)), "assign", "administrator")
    assert act(people["admin"], database, "edit", environment=b.pk) == 200
    assert len(planned(ask(people["admin"], env_target(b)))) == 1
