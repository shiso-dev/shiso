"""The permission Add clients and projects: who may add, the one access line the adder gets, the
place "Only what they add", and that adding gives nothing else (decision 120)."""

import threading
from datetime import timedelta
from typing import Any

import pytest
from django.db import connection
from django.db.models.signals import pre_save
from django.utils import timezone

from base.accounts.models import Grant, PersonCapability, Role, RoleCapability, User
from base.audit.models import AuditEvent
from base.tenancy.models import Client, Project

from .authority_helpers import world as world  # noqa: F401
from .invitations_grants_helpers import api_as, make_admin, make_user
from .m02_world import ensure_roles
from .outbox_helpers import committed

pytestmark = pytest.mark.django_db
PERMISSION = "add_clients"
CLIENTS = "/api/v1/models/tenancy.client/"
PROJECTS = "/api/v1/models/tenancy.project/"
GRANTS = "/api/v1/models/accounts.grant/"
REASON = "Only people with the permission Add clients and projects can add one."
ROLES = ("administrator", "operations", "developer", "functional_consultant")
LINES = ("client", "project", "environment", "only_added", "ended", "with_end")


def add_line(user: User, world: Any, role: str, line: str) -> Grant:
    more: dict[str, Any] = {
        "client": {"client": world.a},
        "project": {"project": world.a1},
        "environment": {"environment": world.envs["A1-stg"]},
        "only_added": {"only_added": True},
        "ended": {"client": world.a, "expires_at": timezone.now() - timedelta(days=1)},
        "with_end": {"client": world.a, "expires_at": timezone.now() + timedelta(days=9)},
    }[line]
    return Grant.objects.create(user=user, role=Role.objects.get(key=role), **more)


def adder(world: Any, line: str, role: str = "developer", name: str = "adder") -> User:
    user = make_user(name)
    add_line(user, world, role, line)
    return user


def post_client(user: User, name: str) -> Any:
    return api_as(user).post(CLIENTS, {"name": name, "slug": name.lower()}, format="json")


def post_project(user: User, client: int, name: str = "New") -> Any:
    return api_as(user).post(PROJECTS, {"client": client, "name": name}, format="json")


def lines_of(user: User) -> list[Grant]:
    return list(Grant.objects.filter(user=user).order_by("pk"))


def made_since(user: User, before: list[Grant]) -> list[Grant]:
    return [g for g in lines_of(user) if g.pk not in {old.pk for old in before}]


def nonexistent_like(user: User, client: int, name: str = "New") -> None:
    """A client the person cannot see answers exactly like one that does not exist."""
    hidden, none = post_project(user, client, name), post_project(user, 987654, name)
    assert hidden.status_code == none.status_code == 400, (hidden.content, none.content)
    assert hidden.content.replace(str(client).encode(), b"#") == none.content.replace(
        b"987654", b"#"
    )


def test_the_roles_have_the_default_levels():
    stored = dict(
        RoleCapability.objects.filter(capability=PERMISSION).values_list("role__key", "level")
    )
    assert stored == {
        "administrator": "all",
        "operations": "none",
        "developer": "all",
        "functional_consultant": "all",
    }


@pytest.mark.parametrize("own", [None, "none", "all"])
@pytest.mark.parametrize("line", LINES)
@pytest.mark.parametrize("role", ROLES)
def test_who_adds_what_from_which_line(world, role, line, own):
    if role == "administrator" and line == "only_added":
        pytest.skip("an administrator's line cannot have that place")
    user = adder(world, line, role)
    if own:
        PersonCapability.objects.create(user=user, capability=PERMISSION, level=own)
    live = line != "ended"
    may = live and (own == "all" or (own is None and role != "operations"))
    before = lines_of(user)
    if not may:
        for response in (
            post_client(user, "Fresh"),
            post_project(user, world.a.pk),
            post_project(user, world.b.pk),
        ):
            assert response.status_code == 403, response.content
        assert not Client.objects.filter(name="Fresh").exists()
        assert not Project.objects.filter(name="New").exists()
        assert made_since(user, before) == []
        return
    nonexistent_like(user, world.b.pk)
    if line == "only_added":
        nonexistent_like(user, world.a.pk)
    else:
        response = post_project(user, world.a.pk)
        assert response.status_code == 201, response.content
    response = post_client(user, "Fresh")
    assert response.status_code == 201, response.content
    fresh = Client.objects.get(name="Fresh")
    assert post_project(user, fresh.pk, "Inside").status_code == 201
    added = made_since(user, before)
    # a line on the new project only where the line held does not reach it already
    reaches = line in ("client", "with_end")
    new_project = [] if reaches or line == "only_added" else ["project"]
    kinds = ["client" if g.client_id else "project" for g in added]
    assert kinds == [*new_project, "client"]
    assert {g.role.key for g in added} == {role}
    ends = {g.expires_at for g in added}
    assert ends == {before[0].expires_at}
    if new_project:
        assert added[0].project == Project.objects.get(client=world.a, name="New")
    assert added[-1].client_id == fresh.pk
    seen = api_as(user).get(f"{CLIENTS}{fresh.pk}")
    assert seen.status_code == 200, seen.content


@pytest.mark.parametrize("line", ["client", "project", "environment", "only_added"])
def test_an_inactive_client_takes_no_project(world, line):
    user = adder(world, line)
    assert post_client(user, "Mine").status_code == 201
    mine = Client.objects.get(name="Mine")
    Client.objects.filter(pk__in=[mine.pk, world.a.pk, world.b.pk]).update(is_active=False)
    response = post_project(user, mine.pk, "Late")
    assert response.status_code in (400, 409), response.content
    assert b"inactive" in response.content
    nonexistent_like(user, world.b.pk)
    assert not Project.objects.filter(name__in=["Late", "New"]).exists()


def test_a_name_taken_at_a_hidden_client_tells_nothing(world):
    user = adder(world, "client")
    assert post_project(user, world.a.pk, "First").status_code == 201
    nonexistent_like(user, world.b.pk, world.b1.name)


@pytest.mark.parametrize("who", ["nobody", "nobody_with_own_all"])
def test_without_a_live_line_nothing_is_added(world, who):
    user = make_user(who)
    if who == "nobody_with_own_all":
        PersonCapability.objects.create(user=user, capability=PERMISSION, level="all")
    assert post_client(user, "Fresh").status_code == 403
    assert post_project(user, world.a.pk).status_code == 403
    assert not Client.objects.filter(name="Fresh").exists()
    permitted = adder(world, "client")  # the permission is there, this person has none of it
    assert post_client(permitted, "Permitted").status_code == 201


@pytest.mark.parametrize("own", [None, "all"])
@pytest.mark.parametrize("owner_role", ["administrator", "developer"])
def test_a_service_account_adds_nothing(world, owner_role, own):
    owner = make_admin() if owner_role == "administrator" else adder(world, "client", "developer")
    service = User.objects.create(
        username="svc", is_service_account=True, service_account_owner=owner
    )
    Grant.objects.create(user=service, role=Role.objects.get(key="developer"), client=world.a)
    if own:
        PersonCapability.objects.create(user=service, capability=PERMISSION, level=own)
    assert post_client(service, "BySvc").status_code == 403
    assert post_project(service, world.a.pk).status_code == 403
    assert not Client.objects.filter(name="BySvc").exists()
    for model in ("tenancy.client", "tenancy.project"):
        view = api_as(service).get(f"/api/v1/views/{model}").json()
        assert view["create"]["allowed"] is False
    assert post_client(owner, "ByOwner").status_code == 201


def test_two_people_lines_the_one_that_ends_last_then_the_oldest_gives_the_role(world):
    later = timezone.now() + timedelta(days=30)
    sooner = timezone.now() + timedelta(days=3)

    def two(name: str, first: tuple[str, Any], second: tuple[str, Any]) -> Grant:
        user = make_user(name)
        for (role, ends), client in zip((first, second), (world.a, world.b), strict=True):
            Grant.objects.create(
                user=user, role=Role.objects.get(key=role), client=client, expires_at=ends
            )
        before = lines_of(user)
        assert post_client(user, name).status_code == 201
        [new] = made_since(user, before)
        return new

    new = two("later", ("developer", sooner), ("functional_consultant", later))
    assert (new.role.key, new.expires_at) == ("functional_consultant", later)
    new = two("never", ("developer", None), ("functional_consultant", later))
    assert (new.role.key, new.expires_at) == ("developer", None)
    new = two("oldest", ("functional_consultant", None), ("developer", None))
    assert new.role.key == "functional_consultant"
    # a line that does not give the permission is never copied, however long it lasts
    new = two("skips", ("operations", None), ("developer", sooner))
    assert (new.role.key, new.expires_at) == ("developer", sooner)


def test_adding_gives_nothing_else(world):
    user = adder(world, "only_added", "functional_consultant")
    assert post_client(user, "Fresh").status_code == 201
    fresh = Client.objects.get(name="Fresh")
    assert post_project(user, fresh.pk, "Inside").status_code == 201
    project = Project.objects.get(name="Inside")
    api = api_as(user)
    for url, body in (
        (f"{CLIENTS}{fresh.pk}", {"name": "Other"}),
        (f"{PROJECTS}{project.pk}", {"name": "Other"}),
    ):
        assert api.patch(url, body, format="json").status_code == 403
        assert api.delete(url).status_code == 403
    assert api.post(f"{CLIENTS}{fresh.pk}/actions/deactivate", {}).status_code == 403
    environment = {"project": project.pk, "name": "Stg", "kind": "staging"}
    response = api.post("/api/v1/models/tenancy.environment/", environment, format="json")
    assert response.status_code == 403
    assert (Client.objects.get(pk=fresh.pk).name, project.environments.count()) == ("Fresh", 0)


def test_the_client_the_line_and_the_history_are_written_together(world):
    user = adder(world, "only_added")
    assert post_client(user, "Whole").status_code == 201
    whole = Client.objects.get(name="Whole")
    [new] = Grant.objects.filter(user=user, client=whole)
    events = AuditEvent.objects.filter(actor=user)
    assert events.filter(action="client.created", target_id=str(whole.pk)).exists()
    assert events.filter(action="grant.created", target_id=str(new.pk)).exists()

    def broken(**kwargs: Any) -> None:
        raise RuntimeError("the line cannot be written")

    pre_save.connect(broken, sender=Grant)
    try:
        with pytest.raises(RuntimeError):
            post_client(user, "Half")
    finally:
        pre_save.disconnect(broken, sender=Grant)
    assert not Client.objects.filter(name="Half").exists()
    assert not AuditEvent.objects.filter(actor=user, detail__name="Half").exists()
    assert events.filter(action="client.created").count() == 1


@pytest.mark.parametrize("change", ["line ended", "role changed"])
def test_a_right_that_goes_away_before_the_line_is_written_saves_nothing(world, change):
    user = adder(world, "only_added")
    hit: list[bool] = []

    def take_away(**kwargs: Any) -> None:
        hit.append(True)
        if change == "line ended":
            Grant.objects.filter(user=user).update(expires_at=timezone.now() - timedelta(1))
        else:
            RoleCapability.objects.filter(role__key="developer", capability=PERMISSION).update(
                level="none"
            )

    pre_save.connect(take_away, sender=Client)
    try:
        response = post_client(user, "Late")
    finally:
        pre_save.disconnect(take_away, sender=Client)
    assert hit, f"the client was never written: {response.status_code} {response.content!r}"
    assert response.status_code in (403, 409), response.content
    assert not Client.objects.filter(name="Late").exists()
    assert len(lines_of(user)) == 1


@committed
@pytest.mark.parametrize("names", [("Same", "Same"), ("One", "Two")])
def test_two_requests_at_the_same_time_give_one_line_for_each_client(names):
    ensure_roles()
    user = make_user("twice")
    Grant.objects.create(user=user, role=Role.objects.get(key="developer"), only_added=True)
    barrier = threading.Barrier(2, timeout=30)
    answers: list[int] = []

    def add(name: str) -> None:
        try:
            barrier.wait()
            answers.append(post_client(User.objects.get(pk=user.pk), name).status_code)
        finally:
            connection.close()

    threads = [threading.Thread(target=add, args=(name,)) for name in names]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    made = len(set(names))
    assert sorted(answers) in ([[201, 201]] if made == 2 else [[201, 400], [201, 409]])
    assert Client.objects.count() == made
    new = Grant.objects.filter(user=user, client__isnull=False)
    assert sorted(new.values_list("client__name", flat=True)) == sorted(set(names))


def grant_body(user: User, role: str, **more: Any) -> dict[str, Any]:
    return {"user": user.pk, "role": role, **more}


def test_a_line_for_only_what_they_add_is_asked_for_by_name(world):
    admin, target = make_admin(), make_user("newcomer")
    api = api_as(admin)
    refused = [
        grant_body(target, "functional_consultant"),
        grant_body(target, "functional_consultant", only_added=False),
        grant_body(target, "functional_consultant", only_added=True, client=world.a.pk),
        grant_body(target, "administrator", only_added=True),
    ]
    for body in refused:
        response = api.post(GRANTS, body, format="json")
        assert response.status_code == 400, (body, response.content)
    assert lines_of(target) == []
    body = grant_body(target, "functional_consultant", only_added=True)
    response = api.post(GRANTS, body, format="json")
    assert response.status_code == 201, response.content
    assert response.json()["scope_label"] == "Only what they add"
    assert response.json()["only_added"] is True
    [made] = lines_of(target)
    assert (made.only_added, made.client, made.project, made.environment) == (
        True,
        None,
        None,
        None,
    )


def test_such_a_line_reaches_nothing_but_opens_the_lists(world):
    user = adder(world, "only_added", "functional_consultant")
    api = api_as(user)
    for url in (CLIENTS, PROJECTS, "/api/v1/models/tenancy.environment/"):
        response = api.get(url)
        assert (response.status_code, response.json()["results"]) == (200, []), url
    assert api.get(f"{CLIENTS}{world.a.pk}").status_code == 404
    assert api.get(f"{PROJECTS}{world.a1.pk}").status_code == 404


def test_a_permission_about_things_of_nobody_counts_on_such_a_line(world):
    user = adder(world, "only_added")
    from base.accounts.authority import AuthorityContext

    PersonCapability.objects.create(user=user, capability="discover_hosts", level="all")
    assert AuthorityContext.for_user(user, "discover_hosts").holds("discover_hosts", "all")
    response = api_as(user).get("/api/v1/models/discovery.scan/")
    assert response.status_code == 200, response.content


@pytest.mark.parametrize("model", ["tenancy.client", "tenancy.project"])
def test_the_list_says_why_one_may_not_add(world, model):
    may = adder(world, "client", "developer", "may")
    may_not = adder(world, "client", "operations", "may-not")
    assert api_as(may).get(f"/api/v1/views/{model}").json()["create"] == {"allowed": True}
    create = api_as(may_not).get(f"/api/v1/views/{model}").json()["create"]
    assert create == {"allowed": False, "reason": REASON, "quiet": True}
    url = f"/api/v1/models/{model}/"
    response = api_as(may_not).post(url, {"name": "x", "client": world.a.pk}, format="json")
    assert (response.status_code, response.json()["detail"]) == (403, REASON)


def test_the_right_to_add_does_not_show_an_assigned_client_to_who_may_not_view_projects(world):
    """The row that lets the adder read is no way round View projects."""
    user = adder(world, "client", "developer")
    assert api_as(user).get(f"{CLIENTS}{world.a.pk}").status_code == 200
    assert post_client(user, "Fresh").status_code == 201
    PersonCapability.objects.create(user=user, capability="view_inventory", level="none")
    api = api_as(user)
    listed = api.get(CLIENTS)
    assert listed.status_code == 403 or listed.json()["results"] == [], listed.content
    assert api.get(f"{CLIENTS}{world.a.pk}").status_code in (403, 404)
