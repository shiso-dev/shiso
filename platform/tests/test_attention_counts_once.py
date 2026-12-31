"""The number on a client is the number of its rows on Attention: both come from the sources that
the modules declare in their `shell.py`, for what the caller may see and nothing else."""

from collections import Counter
from collections.abc import Iterable
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from backup.models import Backup, BackupCopy
from backup.tests.enterprise_helpers import backed_up
from base import shell_parts
from base.accounts.models import Grant, Role, User
from base.audit.models import ServerError
from base.backup_storage.models import Destination
from base.runner import runs
from base.shell_parts import SOON, AttentionKind, AttentionSource, attention_item
from base.tenancy.models import Client, Environment, Project
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from discovery.models import DriftProposal, Resource
from discovery.tests.discovery_access_helpers import seed_resource
from fleet.agents import tools
from fleet.agents.api import HostViewSet
from fleet.agents.models import Host
from fleet.operations.models import Operation, OperationTarget
from fleet.tests.agents_helpers import make_agent, make_host, make_operation
from fleet.tests.operations_helpers import set_state
from monitoring.tests.alerts_helpers import make_incident
from shiso import attention
from source.models import Repository

pytestmark = pytest.mark.django_db
ROLES = ("developer", "operations", "functional_consultant")


def operation(state: str, *environments: Environment, by: User | None = None) -> Operation:
    made = make_operation()
    for env in environments:
        OperationTarget.objects.create(
            operation=made, target_environment=env, client_id=env.client_id
        )
    set_state(Operation.objects.filter(pk=made.pk), state, principal=by or made.principal)
    return made


def shared(name: str, isolation: str, *environments: Environment) -> Resource:
    """An Odoo service that these environments share, adopted into the first."""
    found = seed_resource(make_host(), name, environments[0])
    members = [{"environment": env.pk, "client": env.client_id} for env in environments]
    Resource.objects.filter(pk=found.pk).update(
        derived={"shared": True, "isolation": isolation, "members": members}
    )
    return found


def foreign_backup(env: Environment) -> Backup:
    """A backup of this environment, and after it a run of the job that SHISO did not start."""
    now = timezone.now()
    return Backup.objects.create(
        environment=env, environment_name=env.name, project_name=env.project.name,
        client_name=env.client.name, database_name="acme", step_id="step-1",
        state=Backup.State.FAILED, error="storage_full", started_at=now, foreign_at=now,
    )  # fmt: skip


def waits_for_restic(host: Host, env: Environment) -> None:
    """A copy of a backup from this server that found no restic there."""
    found = seed_resource(host, "uncopied", env)
    backup = backed_up(env, 100, of=found)
    where = Destination.objects.create(name="Store", kind="s3")
    BackupCopy.objects.create(backup=backup, destination=where, error="restic_missing")


def silent(project: Project) -> Repository:
    """A repository that worked once and was not reached for two days."""
    return Repository.objects.create(
        project=project, address="https://git.example.com/acme/x.git", host="git.example.com",
        path="acme/x", state="unreachable", reached_at=timezone.now() - timedelta(days=2),
    )  # fmt: skip


def enterprise(env: Environment, days: int) -> Backup:
    """A backup of a database of its own whose Odoo Enterprise ends in `days` days, with the Odoo ID
    of all others and a check by Odoo that is too old."""
    found = seed_resource(make_host(), f"db-{env.name}", env)
    Resource.objects.filter(pk=found.pk).update(kind="database")
    asked = timezone.now() - timedelta(days=30)
    made: Backup = backed_up(env, days, of=found, odoo_id="a" * 64, odoo_checked_at=asked)
    return made


@pytest.fixture
def people(world) -> dict[str, User]:  # noqa: F811
    found = {"administrator": make_admin()}
    for role in ROLES:
        found[role] = make_user(role)
        Grant.objects.create(user=found[role], role=Role.objects.get(key=role), client=world.a)
        Grant.objects.create(user=found[role], role=Role.objects.get(key=role), client=world.b)
    found["person of A"] = make_user("person-of-a")
    found["service account"] = User.objects.create(
        username="svc-a", is_service_account=True, service_account_owner=found["administrator"]
    )
    for name in ("person of A", "service account"):
        Grant.objects.create(
            user=found[name], role=Role.objects.get(key="developer"), client=world.a
        )
    env = world.envs["A1-stg"]
    for name, part in (
        ("person of a project", {"project": env.project}),
        ("person of an environment", {"environment": env}),
    ):
        found[name] = make_user(name.replace(" ", "-"))
        Grant.objects.create(user=found[name], role=Role.objects.get(key="developer"), **part)
    return found


@pytest.fixture
def every_kind(world, people, monkeypatch) -> Any:  # noqa: F811
    """One row or more of every kind that Attention knows."""
    envs = world.envs
    operation("waiting_for_approval", envs["A1-stg"])
    operation("failed", envs["A1-prod"], envs["A1-stg"])  # one client, two environments
    operation("needs_attention", envs["A1-stg"], envs["B1-stg"])
    for person in people.values():
        operation("rejected", envs["A2-stg"], by=person)
    agent, _ = make_agent()  # it answers, but the last scan is old
    stale = seed_resource(agent.host, "old", envs["A2-stg"])
    long_ago = timezone.now() - timedelta(days=90)
    Resource.objects.filter(pk=stale.pk).update(last_seen=long_ago)
    DriftProposal.objects.create(resource=stale, changes={"port": {"from": 1, "to": 2}})
    loose = seed_resource(make_host(), "loose")
    Resource.objects.filter(pk=loose.pk).update(kind="database")
    shared("both-clients", "needs_separation", envs["A1-stg"], envs["B1-stg"])
    shared("one-project", "same_project_not_approved", envs["A1-stg"], envs["A1-prod"])
    make_host(enrolled=True)  # not heard from: offline; the others still wait to enrol
    make_incident(environment=envs["A2-stg"])
    make_incident(host=make_host(), event_type="agent_offline")
    foreign_backup(envs["A1-prod"])
    for name, days in (("A1-prod", -1), ("B1-prod", 10)):  # Odoo Enterprise ended, and ends soon
        enterprise(envs[name], days)
    silent(envs["A1-prod"].project)
    # SHISO could not download a program, and a server's agent is too old to get it
    monkeypatch.setattr(tools, "failure", lambda program: "the publisher did not answer")
    monkeypatch.setattr(tools, "release_version", lambda: "99.0.0")
    waits_for_restic(agent.host, envs["A2-stg"])
    monkeypatch.setattr(runs, "any_job_since", lambda: long_ago)
    return world


def numbers(user: User) -> dict[int, int]:
    response = api_as(user).get("/api/v1/models/tenancy.client/?page_size=100")
    assert response.status_code == 200, response.content
    return {row["id"]: row["attention_count"] for row in response.json()["results"]}


def page(user: User, **query: Any) -> dict[str, Any]:
    response = api_as(user).get("/api/v1/attention", {"page_size": 100, **query})
    assert response.status_code == 200, response.content
    found: dict[str, Any] = response.json()
    # a number on a client counts what is behind a line, not the lines
    found["count"] = sum(row["count"] for row in found["results"])
    return found


# --- one number ----------------------------------------------------------------------------------


ONLY_A = ("person of A", "service account", "person of a project", "person of an environment")


@pytest.mark.parametrize("who", ["administrator", *ROLES, *ONLY_A])
def test_the_number_on_a_client_is_the_number_of_its_rows(every_kind, people, who):
    found = numbers(people[who])
    only_a = who in ONLY_A
    assert set(found) == ({every_kind.a.pk} if only_a else {every_kind.a.pk, every_kind.b.pk})
    assert all(found.values())  # nobody's test compares nothing with nothing
    assert found == {client: page(people[who], client=client)["count"] for client in found}


def test_the_world_of_these_tests_has_a_row_of_every_kind(every_kind, people):
    shown = {row["kind"] for row in page(people["administrator"])["results"]}
    assert shown == set(attention.KINDS)


def test_an_operation_counts_once_for_each_of_its_clients(world, people):  # noqa: F811
    boss = people["administrator"]
    before = numbers(boss)
    operation("failed", world.envs["A1-stg"], world.envs["B1-stg"])
    assert numbers(boss) == {pk: n + 1 for pk, n in before.items()}
    operation("failed", world.envs["A1-stg"], world.envs["A1-prod"])
    assert numbers(boss) == {world.a.pk: before[world.a.pk] + 2, world.b.pk: before[world.b.pk] + 1}


# --- a source of the test's own ------------------------------------------------------------------


@pytest.fixture
def only_source(monkeypatch):
    """only_source(source): the one source there is. It gives back what was asked of it."""

    def use(clients: Iterable[int], *, counts: bool, **who: Any) -> list[str]:
        asked: list[str] = []

        def items(request: Any, view: Any) -> list[dict[str, Any]]:
            asked.append("items")
            now = timezone.now()
            return [
                attention_item(kind, SimpleNamespace(pk=1), "x", now, "/x", set(clients))
                for kind in ("test_kind", "not_declared")
            ]

        def count(request: Any, view: Any) -> Iterable[int]:
            asked.append("clients")
            return clients

        kind = AttentionKind("test_kind", "Test", SOON, "info", "bell")
        source = AttentionSource(items, (kind,), clients=count if counts else None, **who)
        parts = shell_parts.Parts((source,), (), (), None)
        monkeypatch.setattr(shell_parts, "load", lambda: parts)
        monkeypatch.setattr(attention, "SOURCES", (source,))
        monkeypatch.setattr(attention, "KIND", {kind.key: kind})
        return asked

    return use


def test_a_source_that_fails_never_stops_the_client_list_or_a_new_client(
    world,  # noqa: F811
    people,
    monkeypatch,
):
    def broken(request, view):
        yield world.a.pk
        raise RuntimeError("the module is broken")

    kind = AttentionKind("test_kind", "Test", SOON, "info", "bell")
    sources = tuple(
        AttentionSource(lambda *_: [], (kind,), permission="administrator", clients=clients)
        for clients in (broken, lambda *_: [world.b.pk])
    )
    monkeypatch.setattr(shell_parts, "load", lambda: shell_parts.Parts(sources, (), (), None))
    boss = people["administrator"]
    assert numbers(boss) == {world.a.pk: 0, world.b.pk: 1}
    # by its text: errors are stored on a connection of their own, so other tests' ones stay
    assert ServerError.objects.filter(message="the module is broken").count() == 1
    made = api_as(boss).post(
        "/api/v1/models/tenancy.client/",
        {"name": "New", "slug": "new"},
        format="json",
        HTTP_IDEMPOTENCY_KEY="k1",
    )
    assert made.status_code == 201, made.content


def test_a_source_that_says_nothing_about_clients_counts_by_its_rows(world, people, only_source):  # noqa: F811
    only_source([world.a.pk], counts=False, permission="administrator")
    boss = people["administrator"]
    # The row of a kind that the source did not declare is on no page, so it is in no number.
    assert numbers(boss) == {world.a.pk: 1, world.b.pk: 0}
    assert page(boss, client=world.a.pk)["count"] == 1


def test_a_source_that_gives_its_clients_is_not_asked_for_its_rows(world, people, only_source):  # noqa: F811
    asked = only_source(
        [world.a.pk, world.a.pk, world.b.pk], counts=True, permission="administrator"
    )
    assert numbers(people["administrator"]) == {world.a.pk: 2, world.b.pk: 1}
    assert asked == ["clients"]


@pytest.mark.parametrize("counts", [True, False], ids=["clients", "rows"])
@pytest.mark.parametrize(
    "who", [{"permission": "administrator"}, {"viewset": HostViewSet}], ids=["permission", "list"]
)
def test_a_source_the_caller_may_not_see_adds_nothing_and_is_not_asked(
    world,  # noqa: F811
    people,
    only_source,
    who,
    counts,
):
    asked = only_source([world.a.pk], counts=counts, **who)
    assert numbers(people["person of A"]) == {world.a.pk: 0}
    assert asked == []
    assert numbers(people["administrator"])[world.a.pk] == 1
    assert asked == ["clients" if counts else "items"]


# --- what it costs -------------------------------------------------------------------------------


@pytest.mark.parametrize(("who", "most"), [("administrator", 18), ("developer", 24)])
def test_the_client_list_needs_no_more_queries_than_before(every_kind, people, who, most):
    """`most` was measured when every module still counted its own part. Since then four more: each
    source costs one query, backups and repositories are new ones, and what backups say about Odoo
    Enterprise costs two: the last backups of the caller, and who else has their Odoo IDs."""
    person, needed = people[who], Counter[int]()
    numbers(person)  # the settings are read once for many requests, not by each
    for total in (3, 50):
        for n in range(Client.objects.count(), total):
            client = Client.objects.create(name=f"C{n}", slug=f"c{n}")
            project = Project.objects.create(client=client, name=f"P{n}")
            env = Environment.objects.create(
                project=project, client=client, name=f"E{n}", kind="production"
            )
            operation("failed", env)
            make_incident(environment=env)
            foreign_backup(env)
            enterprise(env, 10)
            silent(project)
            if who != "administrator":
                Grant.objects.create(user=person, role=Role.objects.get(key=who), client=client)
        with CaptureQueriesContext(connection) as captured:
            assert len(numbers(person)) == total
        needed[total] = len(captured)
    print(f"queries of the client list for {who}: {dict(needed)}")
    assert max(needed.values()) <= most, dict(needed)
