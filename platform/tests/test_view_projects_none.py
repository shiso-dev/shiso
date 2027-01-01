"""The permission "View projects" does what its help says: with "None" a person reads no client,
project or environment, nor anything that would name one; everybody else reads what they read
before. And the words of the level "All" are true."""

from collections.abc import Callable
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from backup.models import Backup
from base.accounts import person_permissions, role_levels
from base.accounts.authority import AuthorityContext, covers_targets, has_capability
from base.accounts.models import Grant, PersonCapability, Role, RoleCapability, User
from base.backup_storage.models import Destination
from base.tenancy.models import Client, Environment, Project
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.tests.mfa_helpers import add_totp
from base.tracking import track
from discovery.models import Scan
from discovery.tests.discovery_access_helpers import seed_resource
from fleet.operations import approvals, services
from fleet.operations.models import OperationTarget
from fleet.tests.agents_helpers import make_host, make_operation
from fleet.tests.operations_helpers import set_state
from mail.access import chatter_api, readers
from mail.models import Message, Notification
from monitoring import incident_api, recipients
from source.models import Repository
from tests.chatter_world import build, incident, url

pytestmark = pytest.mark.django_db

MODELS = "/api/v1/models"
TENANCY = ("tenancy.client", "tenancy.project", "tenancy.environment")


def person(name: str, *lines: tuple[str, dict[str, Any]], **overrides: str) -> User:
    user = make_user(name)
    for role, scope in lines:
        Grant.objects.create(user=user, role=Role.objects.get(key=role), **scope)
    for capability, level in overrides.items():
        PersonCapability.objects.create(user=user, capability=capability, level=level)
    return user


def role_has_none(role: str, capability: str = "view_inventory") -> None:
    assert RoleCapability.objects.filter(role__key=role, capability=capability).update(level="none")


@pytest.fixture
def world() -> Any:
    """Two clients, each with a project, an environment, an incident, a foreign backup, an
    operation, an adopted database, a repository, a backup destination and a message for Ann."""
    made = build()
    for side in (made.a, made.b):
        env = side.env
        side.incident = incident(env, made.admin)
        now = timezone.now()
        side.backup = Backup.objects.create(
            environment=env, environment_name=env.name, project_name=env.project.name,
            client_name=env.client.name, database_name="acme", step_id=f"step-{env.pk}",
            state=Backup.State.FAILED, error="storage_full", started_at=now, foreign_at=now,
        )  # fmt: skip
        side.operation = make_operation()
        OperationTarget.objects.create(
            operation=side.operation, target_environment=env, client_id=env.client_id
        )
        set_state(type(side.operation).objects.filter(pk=side.operation.pk), "failed")
        side.resource = seed_resource(make_host(), f"db-of-{env.name}", env)
        address = f"git@git.example.com:{env.project.pk}/odoo.git"
        side.repository = Repository.objects.create(project=env.project, address=address)
        Destination.objects.create(name=f"Store of {env.client.name}", client=env.client)
        for record in (env.client, env.project, env):
            said = Message.objects.create(
                model=record._meta.label, record_id=str(record.pk), kind="message", body="Hello"
            )
            Notification.objects.create(message=said, person=made.ann, channel="bell")
    return made


def names(side: Any) -> tuple[str, ...]:
    return (side.client.name, side.project.name, side.env.name, f"db-of-{side.env.name}")


def addresses(side: Any) -> list[str]:
    """Every way the API gives a record of one client, or anything that names it."""
    client, project, env = side.client, side.project, side.env
    return [
        *(f"{MODELS}/{model}/" for model in TENANCY),
        f"{MODELS}/tenancy.client/{client.pk}",
        f"{MODELS}/tenancy.project/{project.pk}",
        f"{MODELS}/tenancy.environment/{env.pk}",
        f"{MODELS}/tenancy.project/?client={client.pk}",
        f"{MODELS}/tenancy.environment/?project={project.pk}",
        f"{MODELS}/monitoring.incident/",
        f"{MODELS}/monitoring.incident/{side.incident.pk}",
        f"{MODELS}/backup.backup/",
        f"{MODELS}/discovery.resource/",
        f"{MODELS}/discovery.resource/{side.resource.pk}",
        f"{MODELS}/operations.operation/",
        f"{MODELS}/operations.operation/{side.operation.pk}",
        f"{MODELS}/monitoring.maintenancewindow/",
        url(client, "messages"),
        url(project, "messages"),
        url(env, "messages"),
        url(env, "followers"),
        f"{MODELS}/source.repository/",
        f"{MODELS}/source.repository/{side.repository.pk}",
        f"{MODELS}/source.repository/?project={project.pk}",
        f"{MODELS}/backup_storage.destination/",
        f"{MODELS}/mail.notification/",
        "/api/v1/exports/mail.notification",
        "/api/v1/search?q=Client",
        "/api/v1/search?q=Project",
        "/api/v1/search?q=Env",
        "/api/v1/search?q=db-of",
        "/api/v1/attention",
        "/api/v1/navigation-entries",
        "/api/v1/navigation?version=2",
        "/api/v1/exports/tenancy.client",
        "/api/v1/exports/tenancy.project",
        "/api/v1/exports/tenancy.environment",
    ]


def answer(api: Any, address: str) -> tuple[int, str]:
    response = api.get(address)
    body = (
        b"".join(response.streaming_content)
        if getattr(response, "streaming", False)
        else response.content
    )
    return response.status_code, body.decode()


def named(api: Any, side: Any) -> list[str]:
    """The addresses whose answer holds a name of this client, and those that failed."""
    found = []
    for address in addresses(side):
        status, body = answer(api, address)
        if status >= 500 or any(name in body for name in names(side)):
            found.append(f"{status} {address}")
    return found


def pin(user: User, side: Any) -> None:
    for kind, record in (("project", side.project),):
        done = api_as(user).post(
            "/api/v1/navigation-entries",
            {"kind": kind, "object_id": record.pk},
            format="json",
            HTTP_IDEMPOTENCY_KEY=f"{user.pk}-{kind}-{record.pk}",
        )
        assert done.status_code == 200, done.content


def test_the_addresses_name_the_client_to_a_person_who_may_view(world):
    """So that the silence below means something."""
    ann = world.ann
    pin(ann, world.a)
    seen = {a.split(" ", 1)[1] for a in named(api_as(ann), world.a)}
    assert {f"{MODELS}/tenancy.client/", "/api/v1/search?q=Env", "/api/v1/attention"} <= seen
    assert {f"{MODELS}/discovery.resource/", "/api/v1/navigation-entries"} <= seen
    assert {f"{MODELS}/source.repository/", f"{MODELS}/backup_storage.destination/"} <= seen
    assert f"{MODELS}/mail.notification/" in seen


# None on every line -------------------------------------------------------------------------------


def test_with_none_nothing_names_a_client(world):
    ann = world.ann
    pin(ann, world.a)
    PersonCapability.objects.create(user=ann, capability="view_inventory", level="none")
    assert named(api_as(ann), world.a) == []
    assert named(api_as(ann), world.b) == []


def test_servers_and_scans_name_no_client_to_who_runs_scans_and_may_not_view(world):
    """The two server permissions still open every server and scan; no client is named there."""
    levels = {key: "all" for key in CASES if key != "view_inventory"}
    user = person(
        "scanner", ("developer", {"client": world.a.client}), view_inventory="none", **levels
    )
    api, side = api_as(user), world.a
    host = side.resource.host
    Scan.objects.create(operation=side.operation, host=host, state=Scan.State.SUCCEEDED)
    assert named(api, side) == []
    assert api.get(f"{MODELS}/agents.host/{host.pk}").status_code == 200
    more = [
        f"{MODELS}/agents.host/",
        f"{MODELS}/agents.host/{host.pk}",
        f"{MODELS}/discovery.scan/",
        f"{MODELS}/discovery.candidate/",
        url(host, "messages"),
        "/api/v1/exports/agents.host",
        "/api/v1/search?q=db-of",
        "/api/v1/search?q=Env",
    ]
    own = [side.client.name, side.project.name, side.env.name]
    found = []
    for address in more:
        status, body = answer(api, address)
        if status >= 500 or any(name in body for name in own):
            found.append(f"{status} {address}")
    assert found == []


def test_with_none_the_lists_refuse_and_the_menus_go(world):
    user = person("none", ("developer", {"client": world.a.client}), view_inventory="none")
    api, side = api_as(user), world.a
    records = (side.client, side.project, side.env)
    for model, record in zip(TENANCY, records, strict=True):
        for address in (f"{MODELS}/{model}/", f"{MODELS}/{model}/{record.pk}"):
            assert api.get(address).status_code == 403, address
        assert api.get(f"/api/v1/exports/{model}").status_code in (403, 404), model
    assert api.get(f"{MODELS}/backup.backup/").status_code == 403
    menu = api.get("/api/v1/navigation?version=2").content.decode()
    assert '"/projects"' not in menu and '"/clients"' not in menu


def test_with_none_no_alert_mail_no_log_and_no_mention(world):
    user = person("ops", ("operations", {"client": world.a.client}))
    env = world.a.env
    assert user in recipients.recipients_for(world.a.incident)
    assert allowed_logs(user, world)
    PersonCapability.objects.create(user=user, capability="view_inventory", level="none")
    assert user not in recipients.recipients_for(world.a.incident)
    assert not recipients.still_receives(user, world.a.incident)
    assert not allowed_logs(user, world)
    for record in (world.a.client, world.a.project, env):
        api = chatter_api(record._meta.label_lower)
        assert user not in readers(api, str(record.pk))


# None on one access line, normal on another -------------------------------------------------------


def two_lines(world: Any) -> User:
    role_has_none("functional_consultant")
    return person(
        "two",
        ("developer", {"client": world.a.client}),
        ("functional_consultant", {"client": world.b.client}),
    )


def test_none_on_one_line_takes_that_client_only(world):
    user = two_lines(world)
    api = api_as(user)
    assert named(api, world.b) == []
    seen = {a.split(" ", 1)[1] for a in named(api, world.a)}
    assert {f"{MODELS}/tenancy.client/", f"{MODELS}/discovery.resource/"} <= seen
    for model, record in (
        ("tenancy.client", world.b.client),
        ("tenancy.project", world.b.project),
        ("tenancy.environment", world.b.env),
    ):
        assert api.get(f"{MODELS}/{model}/{record.pk}").status_code == 404, model
    assert user not in recipients.recipients_for(world.b.incident)


def test_a_hidden_environment_of_a_visible_project_is_not_listed_nor_counted(world):
    other = Environment.objects.create(
        project=world.a.project, client=world.a.client, name="Hidden env", kind="staging"
    )
    track(other, world.admin)
    role_has_none("functional_consultant")
    user = person(
        "envs",
        ("developer", {"environment": world.a.env}),
        ("functional_consultant", {"environment": other}),
    )
    api = api_as(user)
    client = api.get(f"{MODELS}/tenancy.client/{world.a.client.pk}").json()
    assert (client["project_count"], client["environment_count"]) == (1, 1)
    project = api.get(f"{MODELS}/tenancy.project/{world.a.project.pk}").json()
    assert project["environment_count"] == 1
    for address in (f"{MODELS}/tenancy.environment/", "/api/v1/search?q=Hidden"):
        assert "Hidden env" not in api.get(address).content.decode(), address


# Nobody loses anything who is not set to None -----------------------------------------------------


@pytest.mark.parametrize("role", ["developer", "operations", "functional_consultant"])
@pytest.mark.parametrize("on", ["client", "project", "env"])
def test_every_shipped_role_reads_what_it_read_before(world, role, on):
    scope = {"env": "environment"}.get(on, on)
    user = person(f"{role}-{on}", (role, {scope: getattr(world.a, on)}))
    assert_reads_a_only(api_as(user), world)


def assert_reads_a_only(api: Any, world: Any) -> None:
    for model, name in zip(TENANCY, names(world.a), strict=False):
        response = api.get(f"{MODELS}/{model}/")
        assert response.status_code == 200
        assert [row["name"] for row in response.json()["results"]] == [name]


def test_administrators_read_everything(world):
    scoped = person("client-admin", ("administrator", {"client": world.a.client}))
    add_totp(scoped)
    assert_reads_a_only(api_as(scoped), world)
    for model in TENANCY:
        assert len(api_as(world.admin).get(f"{MODELS}/{model}/").json()["results"]) == 2


def service_account(owner: User, world: Any) -> User:
    made = User.objects.create(
        username="svc", is_service_account=True, service_account_owner=owner, is_active=True
    )
    Grant.objects.create(user=made, role=Role.objects.get(key="developer"), client=world.a.client)
    return made


def test_a_service_account_reads_as_before_until_its_owner_is_set_to_none(world):
    owner = person("owner", ("developer", {"client": world.a.client}))
    account = service_account(owner, world)
    assert_reads_a_only(api_as(account), world)
    PersonCapability.objects.create(user=owner, capability="view_inventory", level="none")
    assert api_as(account).get(f"{MODELS}/tenancy.client/").status_code == 403


def test_a_person_without_access_is_refused_where_they_saw_an_empty_list(world):
    assert api_as(make_user("stranger")).get(f"{MODELS}/tenancy.client/").status_code == 403


def test_no_administrator_can_be_shut_out(world):
    admin = world.admin
    other = make_admin("second")
    with pytest.raises(ValidationError):
        person_permissions.set_override(other, admin, "view_inventory", "none")
    with pytest.raises(ValidationError):
        role_levels.change_levels(
            admin, Role.objects.get(key="administrator"), {"view_inventory": "none"}
        )
    with pytest.raises(PermissionDenied):
        person_permissions.set_override(world.ann, admin, "view_inventory", "none")
    # "None" set on a person who is made administrator afterwards takes nothing from them.
    late = person("late", ("administrator", {}), view_inventory="none")
    add_totp(late)
    for model in TENANCY:
        assert len(api_as(late).get(f"{MODELS}/{model}/").json()["results"]) == 2


# Every other permission the person page shows -----------------------------------------------------


def allowed_logs(user: User, world: Any) -> bool:
    """What the log relay asks for a staging environment."""
    return world.a.env.pk in AuthorityContext.for_user(user, "view_logs").environment_ids


def changes_a_repository(user: User, world: Any) -> bool:
    url_of_it = f"{MODELS}/source.repository/{world.a.repository.pk}"
    answer = api_as(user).patch(url_of_it, {"use": "submodule"}, format="json")
    assert answer.status_code in (200, 403), answer.content
    return answer.status_code == 200


def may_clear(user: User, world: Any) -> bool:
    env = world.a.env
    done = api_as(user).post(
        f"{MODELS}/tenancy.environment/{env.pk}/actions/clear_history",
        {"count": -1},
        format="json",
    )
    return done.status_code != 403


def may_test_a_destination(user: User, world: Any) -> bool:
    try:
        services.create_operation(
            user, action_type="backup.destination.test", action_version=1, idempotency_key="k",
            arguments={"destination": 999_999},
            targets=[{"type": "environment", "id": world.a.env.pk}],
        )  # fmt: skip
    except PermissionDenied:
        return False
    except ValidationError:  # allowed, and there is no such destination
        pass
    return True


def may_set_up_a_server(user: User, world: Any) -> bool:
    try:
        services.create_operation(
            user, action_type="core.setup.look", action_version=1, idempotency_key="k",
            arguments={"environment": world.a.env.pk, "part": "service", "action": "allow",
                       "control": True, "logs": False},
            targets=[{"type": "host", "id": world.a.resource.host_id}],
        )  # fmt: skip
    except PermissionDenied:
        return False
    except ValidationError:  # allowed, and this server is not ready for it
        pass
    return True


def may_restart(user: User, world: Any) -> bool:
    return services.may_request(
        user, "core.service.restart", [{"type": "environment", "id": world.a.env.pk}]
    )


def reads(user: User, model: str) -> bool:
    return api_as(user).get(f"{MODELS}/{model}/").status_code == 200


# Each shown permission: whether the person still has what its help names.
CASES: dict[str, Callable[[User, Any], bool]] = {
    "view_inventory": lambda u, w: reads(u, "tenancy.client"),
    "add_clients": lambda u, w: (
        api_as(u).post(f"{MODELS}/tenancy.client/", {}, format="json").status_code != 403
    ),
    "take_over_incidents": lambda u, w: (
        incident_api.judge_acknowledge(incident_api.take_over_context(u), w.a.incident) is None
    ),
    "approve_prod_change": lambda u, w: covers_targets(
        approvals.approval_context(u), [{"type": "environment", "id": w.a.env.pk}]
    ),
    "adopt_inventory": lambda u, w: reads(u, "discovery.candidate"),
    "discover_hosts": lambda u, w: reads(u, "discovery.scan"),
    "add_servers": lambda u, w: (
        api_as(u).post(f"{MODELS}/agents.host/", {}, format="json").status_code != 403
    ),
    "manage_connections": may_test_a_destination,
    "manage_servers": may_set_up_a_server,
    "manage_source": changes_a_repository,
    "view_logs": allowed_logs,
    "restart_service": may_restart,
    "mail_clear_history": may_clear,
    "receive_alerts": lambda u, w: u in recipients.recipients_for(w.a.incident),
}


def test_every_shown_permission_has_a_case():
    assert set(CASES) == set(person_permissions.capabilities())


@pytest.mark.parametrize("capability", sorted(CASES))
def test_none_takes_away_what_the_help_names(world, capability):
    levels = {key: "all" for key in CASES}
    holder = person("holder", ("developer", {"client": world.a.client}), **levels)
    if capability == "adopt_inventory":  # the candidate list also opens to who runs scans
        PersonCapability.objects.filter(user=holder, capability="discover_hosts").update(
            level="none"
        )
    assert CASES[capability](holder, world), "held at All"
    PersonCapability.objects.filter(user=holder, capability=capability).update(level="none")
    assert not CASES[capability](holder, world), "set to None"
    targets = [{"type": "environment", "id": world.a.env.pk}]
    assert not has_capability(holder, capability, targets)


# Query counts -------------------------------------------------------------------------------------


@pytest.mark.parametrize("model", TENANCY)
def test_the_lists_cost_the_same_for_one_row_and_for_many(world, model):
    user = person("counted", ("developer", {"client": world.a.client}))
    api = api_as(user)

    def queries() -> int:
        api.get(f"{MODELS}/{model}/")  # warm the caches
        with CaptureQueriesContext(connection) as taken:
            assert api.get(f"{MODELS}/{model}/").status_code == 200
        return len(taken)

    before = queries()
    for n in range(3):
        project = Project.objects.create(client=world.a.client, name=f"More {n}")
        Environment.objects.create(
            project=project, client=world.a.client, name=f"More env {n}", kind="staging"
        )
    for n in range(3):
        Grant.objects.create(
            user=user,
            role=Role.objects.get(key="developer"),
            client=Client.objects.create(name=f"More client {n}", slug=f"more-{n}"),
        )
    assert queries() <= before


def test_the_context_costs_the_same_with_a_line_at_none(world):
    user = two_lines(world)
    with CaptureQueriesContext(connection) as taken:
        context = AuthorityContext.for_user(user)
    assert len(taken) == 3
    assert context.client_ids == {world.a.client.pk}


# The words ----------------------------------------------------------------------------------------

EVERYWHERE = "Everywhere, on every client."
OWN = "Everything the person has access to."


def test_all_says_how_far_it_reaches(world):
    api = api_as(make_admin("words"))
    rows = api.get(f"{MODELS}/accounts.user/{world.ann.pk}").json()["permissions"]
    said = {
        row["capability"]: c["description"]
        for row in rows
        for c in row["choices"]
        if c["value"] == "all"
    }
    everywhere = {"discover_hosts", "add_servers", "manage_servers"}
    own = {
        "add_clients": "Add them. This gives no right to change or delete any.",
        "mail_clear_history": "Everything the person has access to, and the history of servers.",
    }
    assert said == {key: EVERYWHERE if key in everywhere else own.get(key, OWN) for key in said}
    assert everywhere < set(said)
