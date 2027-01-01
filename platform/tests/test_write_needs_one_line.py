"""A change to a record of a client takes ONE access line that both gives the permission and covers
the record. Two lines that each do half are refused: on forms and lists, for actions, over the API
and for service accounts."""

from typing import Any

import pytest

from base.accounts.models import Grant, PersonCapability, RoleCapability, User
from base.tenancy.models import Client, Project
from base.tests.authority_helpers import api_as, grant, make_user
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import make_admin
from base.view_engine import access
from base.view_engine.model_api import ModelAction, with_row
from base.view_engine.registry import VIEWSETS
from fleet.tests.agents_helpers import make_host
from monitoring.tests.alerts_helpers import make_incident
from source.models import Branch, EnvironmentBranch, Repository

pytestmark = pytest.mark.django_db
MODELS = "/api/v1/models/"
# The write rows of the access files that name a permission. A new one needs its cases here.
NAMED = {
    "agents.Host",
    "monitoring.Incident",
    "source.Repository",
    "source.EnvironmentBranch",
}
# developer gives Manage source, operations does not; either order, so neither line wins by place
PAIRS = {"gives at A": ("developer", "operations"), "gives at B": ("operations", "developer")}


def two_lines(world: Any, roles: tuple[str, str], name: str = "two") -> User:
    user = make_user(name)
    grant(user, roles[0], client=world.a)
    grant(user, roles[1], client=world.b)
    return user


def mine_and_other(world: Any, roles: tuple[str, str]) -> tuple[Any, Any]:
    ends = ((world.a, world.a1), (world.b, world.b1))
    return ends if roles[0] == "developer" else ends[::-1]


def url(model: str, pk: int, action: str = "") -> str:
    return f"{MODELS}{model.lower()}/{pk}" + (f"/actions/{action}" if action else "")


def patch(user: User, model: str, record: Any, **data: Any) -> int:
    data = data or {"name": f"Renamed {record.pk}"}  # a client's name is unique
    return api_as(user).patch(url(model, record.pk), data, format="json").status_code


@pytest.fixture
def named_row(monkeypatch: pytest.MonkeyPatch) -> Any:
    """For one test, a model of clients gets a write row that names a permission and has no check of
    its own: only the engine can refuse. Projects and clients have none today."""

    def add(model: str, permission: str = "manage_source", level: str = "assigned") -> None:
        rules = access.load()
        row = access.Row(
            "test:1", "access_trial", model, permission, level, frozenset({"write", "unlink"})
        )
        monkeypatch.setitem(rules.rows, model, [*rules.rows[model], row])

    return add


@pytest.fixture
def probe(monkeypatch: pytest.MonkeyPatch) -> None:
    """An action of a project that leaves all to the access rows."""
    api = VIEWSETS["tenancy.Project"].api
    action = ModelAction(key="probe", run=lambda request, obj, data: {})
    monkeypatch.setitem(
        api.__dict__, "actions", (*api.actions, with_row("tenancy.Project", action))
    )


def test_every_write_row_that_names_a_permission_has_its_cases():
    found = {
        model
        for model, rows in access.load().rows.items()
        for row in rows
        if row.flags & {"write", "unlink"}
        and row.permission not in ("", "administrator")
        and not model.startswith("sample_extension")
    }
    assert found == NAMED


@pytest.mark.parametrize("pair", PAIRS)
@pytest.mark.parametrize("model", ["tenancy.Client", "tenancy.Project"])
def test_a_form_saves_only_where_one_line_gives_and_covers(world, named_row, model, pair):  # noqa: F811
    named_row(model)
    user = two_lines(world, PAIRS[pair])
    mine, other = mine_and_other(world, PAIRS[pair])
    pick = 0 if model == "tenancy.Client" else 1
    assert patch(user, model, mine[pick]) == 200
    assert patch(user, model, other[pick]) == 403
    other[pick].refresh_from_db()
    assert not other[pick].name.startswith("Renamed")
    elsewhere: Any = Client.objects.create(name="C", slug="c")
    if pick:
        elsewhere = Project.objects.create(client=elsewhere, name="C1")
    assert patch(user, model, elsewhere) == 404
    for record, allowed in ((mine[pick], True), (other[pick], False)):
        shown = api_as(user).get(url(model, record.pk)).json()["actions"]["edit"]
        assert shown["allowed"] is allowed, record


@pytest.mark.parametrize("pair", PAIRS)
def test_a_list_offers_the_change_only_where_one_line_gives_and_covers(world, named_row, pair):  # noqa: F811
    named_row("tenancy.Project")
    user = two_lines(world, PAIRS[pair])
    mine, other = mine_and_other(world, PAIRS[pair])
    listed = api_as(user).get(f"{MODELS}tenancy.project/").json()
    rows = {row["id"]: row["actions"]["edit"]["allowed"] for row in listed["results"]}
    assert rows[mine[1].pk] is True
    assert rows[other[1].pk] is False


@pytest.mark.parametrize("pair", PAIRS)
def test_a_delete_needs_one_line(world, named_row, pair):  # noqa: F811
    named_row("tenancy.Project")
    user = two_lines(world, PAIRS[pair])
    mine, other = mine_and_other(world, PAIRS[pair])
    own = Project.objects.create(client=mine[0], name="empty-mine")
    theirs = Project.objects.create(client=other[0], name="empty-other")
    assert api_as(user).delete(url("tenancy.project", theirs.pk)).status_code == 403
    assert Project.objects.filter(pk=theirs.pk).exists()
    assert api_as(user).delete(url("tenancy.project", own.pk)).status_code == 204


@pytest.mark.parametrize("pair", PAIRS)
def test_an_action_needs_one_line(world, named_row, probe, pair):  # noqa: F811
    named_row("tenancy.Project")
    user = two_lines(world, PAIRS[pair])
    mine, other = mine_and_other(world, PAIRS[pair])
    run = api_as(user).post
    assert run(url("tenancy.project", mine[1].pk, "probe"), {}, format="json").status_code == 200
    assert run(url("tenancy.project", other[1].pk, "probe"), {}, format="json").status_code == 403


def test_the_level_and_the_place_come_from_the_same_line(world, named_row):  # noqa: F811
    named_row("tenancy.Project", level="all")
    RoleCapability.objects.update_or_create(
        role__key="operations", capability="manage_source", defaults={"level": "all"}
    )
    user = two_lines(world, ("developer", "operations"))  # assigned at A, all at B
    assert patch(user, "tenancy.project", world.a1) == 403
    assert patch(user, "tenancy.project", world.b1) == 200


@pytest.mark.parametrize("model", ["tenancy.Client", "tenancy.Project"])
def test_a_line_on_one_environment_changes_nothing_above_it(world, named_row, model):  # noqa: F811
    named_row(model)
    user = make_user("env")
    grant(user, "developer", environment=world.envs["A1-stg"])
    record = world.a if model == "tenancy.Client" else world.a1
    assert api_as(user).get(url(model, record.pk)).status_code == 200  # read as the way there
    assert patch(user, model, record) == 403


ADMIN_OWNER, SPLIT, BOTH = "administrator", ("developer", "operations"), ("developer", "developer")


@pytest.mark.parametrize(
    ("own", "owners"),
    [(SPLIT, ADMIN_OWNER), (BOTH, SPLIT), (SPLIT, BOTH)],
    ids=["its own lines", "its owner's lines", "owner covers, its lines do not"],
)
def test_a_service_account_needs_one_line_of_its_own_and_of_its_owner(
    world,
    named_row,
    own,
    owners,  # noqa: F811
):
    named_row("tenancy.Project")
    owner = make_admin("owner") if owners == ADMIN_OWNER else two_lines(world, owners, "owner")
    bot = User.objects.create(username="bot", is_service_account=True, service_account_owner=owner)
    Grant.objects.create(user=bot, role_id=_role(own[0]), client=world.a)
    Grant.objects.create(user=bot, role_id=_role(own[1]), client=world.b)
    assert patch(bot, "tenancy.project", world.a1) == 200
    assert patch(bot, "tenancy.project", world.b1) == 403


def _role(key: str) -> int:
    from base.accounts.models import Role

    return Role.objects.get(key=key).pk


def test_an_open_row_stays_open(world, named_row):  # noqa: F811
    named_row("tenancy.Project", permission="", level="")
    user = two_lines(world, ("developer", "operations"))
    assert patch(user, "tenancy.project", world.a1) == 200
    assert patch(user, "tenancy.project", world.b1) == 200


def test_a_server_belongs_to_no_client_so_any_line_that_gives_will_do(world):  # noqa: F811
    user = make_user("adder")
    grant(user, "developer", client=world.a)
    PersonCapability.objects.create(user=user, capability="add_servers", level="all")
    host = make_host()
    assert patch(user, "agents.host", host) == 200


def test_adding_a_project_brings_no_permission_to_that_client(world, named_row):  # noqa: F811
    """Add clients and projects comes from the line at A, the sight of B from the line there."""
    named_row("tenancy.Project")
    named_row("tenancy.Client")
    user = two_lines(world, ("developer", "operations"))
    repo = repository(world.b1)
    added = api_as(user).post(
        f"{MODELS}tenancy.project/", {"client": world.b.pk, "name": "New at B"}, format="json"
    )
    assert added.status_code == 201, added.content
    assert patch(user, "tenancy.project", world.b1) == 403
    assert patch(user, "tenancy.client", world.b) == 403
    assert patch(user, "source.repository", repo, use="submodule") == 403


# --- the rows of the access files -------------------------------------------------------------


def repository(project: Any, name: str = "x") -> Repository:
    return Repository.objects.create(
        project=project, address=f"git@git.example.com:acme/{name}.git",
        host="git.example.com", path=name,
    )  # fmt: skip


@pytest.mark.parametrize("pair", PAIRS)
def test_a_repository_and_the_branch_of_an_environment_need_one_line(world, pair):  # noqa: F811
    user = two_lines(world, PAIRS[pair])
    mine, other = mine_and_other(world, PAIRS[pair])
    for (_, project), status in ((mine, (200, 204)), (other, (403, 403))):
        repo = repository(project, project.name)
        assert patch(user, "source.repository", repo, use="submodule") == status[0]
        used = repository(project, f"{project.name}-main") if status[0] == 200 else repo
        chosen = EnvironmentBranch.objects.create(
            environment=project.environments.order_by("pk").first(),
            branch=Branch.objects.create(repository=used, name="main", commit="a" * 40),
        )
        gone = api_as(user).delete(url("source.environmentbranch", chosen.pk))
        assert gone.status_code == status[1], gone.content


def test_a_line_on_one_environment_changes_no_repository_of_its_project(world):  # noqa: F811
    user = make_user("env")
    grant(user, "developer", environment=world.envs["A1-stg"])
    assert patch(user, "source.repository", repository(world.a1), use="submodule") == 403


def test_a_service_account_changes_no_repository(world):  # noqa: F811
    owner = make_admin("owner")
    bot = User.objects.create(username="bot", is_service_account=True, service_account_owner=owner)
    grant(bot, "developer", client=world.a)
    assert patch(bot, "source.repository", repository(world.a1), use="submodule") == 403


@pytest.mark.parametrize("record", ["mine", "other", "nobody"])
@pytest.mark.parametrize("gives", ["A", "B"])
def test_taking_over_an_incident_needs_one_line(world, gives, record):  # noqa: F811
    roles = ("developer", "functional_consultant")
    user = two_lines(world, roles if gives == "A" else roles[::-1])
    mine, other = ("A1-stg", "B1-stg") if gives == "A" else ("B1-stg", "A1-stg")
    if record == "nobody":
        incident, want = make_incident(host=make_host(), event_type="agent_offline"), 404
    else:
        env = world.envs[mine if record == "mine" else other]
        incident, want = make_incident(environment=env), 200 if record == "mine" else 403
    action = url("monitoring.incident", incident.pk, "acknowledge")
    assert api_as(user).post(action, {"note": "mine"}, format="json").status_code == want
